import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from jinja2 import Environment, FileSystemLoader, select_autoescape

type ReportMapping = Mapping[str, Any]
type Detail = dict[str, str]

GRAPH_POINT_SIZE = 3
RANGE_SIZE = 2

SUMMARY_FIELDS = (
    ('duration', 'Test duration', 'duration'),
    ('requests_count', 'Total requests', 'count'),
    ('rps', 'Average request rate', 'rps'),
    ('latency', 'Average latency', 'latency'),
    ('error_rate', 'Error rate', 'error'),
    ('timeout_rate', 'Timeout rate', 'timeout'),
)

STATUS_FIELDS = (
    ('1xx_rate', '1xx'),
    ('2xx_rate', '2xx'),
    ('3xx_rate', '3xx'),
    ('4xx_rate', '4xx'),
    ('5xx_rate', '5xx'),
)

METRIC_LABELS = {
    'RPS': 'Requests per second (RPS)',
    'Responses received': 'Responses received',
    'Latency': 'Latency, ms',
    'Errors by request start': 'Errors by request start',
    'Errors by request end': 'Errors by request end',
    'Timeouts by request start': 'Timeouts by request start',
    'Timeouts by request end': 'Timeouts by request end',
    '1xx HTTP status codes': 'HTTP status codes · 1xx',
    '2xx HTTP status codes': 'HTTP status codes · 2xx',
    '3xx HTTP status codes': 'HTTP status codes · 3xx',
    '4xx HTTP status codes': 'HTTP status codes · 4xx',
    '5xx HTTP status codes': 'HTTP status codes · 5xx',
}

MODE_LABELS = {
    'STEADY': 'Steady load',
    'RAMP': 'Ramp load',
    'SPIKE': 'Spike load',
    'SLEEP': 'Pause',
}
FIELD_LABELS = {
    'base_url': 'Base URL',
    'connection_limit': 'Connection limit',
    'ttl_dns_cache': 'DNS cache TTL, s',
    'connection_keepalive_timeout': 'Keep-alive timeout, s',
    'request_timeout': 'Request timeout, s',
    'min_request_pack_delay': 'Minimum request pack delay, s',
    'print_thread_tick': 'Output interval, s',
    'db_path': 'Database file',
    'db_connect_timeout': 'Database connection timeout, s',
    'db_thread_tick': 'Database write interval, s',
    'rps': 'Requests per second',
    'duration': 'Duration, s',
    'start_rps': 'Starting rate, RPS',
    'end_rps': 'Ending rate, RPS',
    'rps_step': 'Rate step, RPS',
    'count': 'Repeat count',
    'weight': 'Request weight',
    'params': 'URL parameters',
    'data': 'Request body',
    'json_body': 'JSON body',
    'cookies': 'Cookies',
    'headers': 'Headers',
}

TEMPLATE_DIRECTORY = Path(__file__).resolve().parent
TEMPLATE_ENVIRONMENT = Environment(
    loader=FileSystemLoader(TEMPLATE_DIRECTORY),
    autoescape=select_autoescape(('html', 'xml')),
)
TEMPLATE = TEMPLATE_ENVIRONMENT.get_template('template.html')


def format_number(value: float, digits: int = 2) -> str:
    return f'{value:,.{digits}f}'


def format_percent(value: float) -> str:
    return f'{format_number(value * 100, 2)}%'


def display_value(value: object) -> str:
    if isinstance(value, bool):
        return 'Yes' if value else 'No'
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(
            value,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            default=str,
        )
    return str(value)


def label_for(key: object) -> str:
    name = str(key)
    return FIELD_LABELS.get(name, name.replace('_', ' ').capitalize())


def prepare_details(values: object) -> list[Detail]:
    if isinstance(values, Mapping):
        pairs = list(values.items())
    elif isinstance(values, Sequence) and not isinstance(values, (str, bytes)):
        pairs = [(index + 1, value) for index, value in enumerate(values)]
    else:
        return []

    return [
        {'label': label_for(key), 'value': display_value(value)}
        for key, value in pairs
    ]


def as_mapping(value: object, *, field: str) -> ReportMapping:
    if not isinstance(value, Mapping):
        raise TypeError(f'{field} must be an object')
    return cast('ReportMapping', value)


def as_mappings(
    value: object,
    *,
    field: str,
    allow_single: bool = False,
) -> list[ReportMapping]:
    if value is None:
        return []
    if isinstance(value, Mapping):
        if allow_single:
            return [cast('ReportMapping', value)]
        raise TypeError(f'{field} must be a list of objects')
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise TypeError(f'{field} must be a list of objects')

    return [
        as_mapping(item, field=f'{field}[{index}]') for index, item in enumerate(value)
    ]


def as_sequence(value: object, *, field: str) -> Sequence[Any]:
    if value is None:
        return ()
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise TypeError(f'{field} must be a list')
    return value


def is_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def mode_width(mode: ReportMapping, *, mode_index: int) -> float:
    max_x = 0.0
    requests = as_mappings(
        mode.get('requests'),
        field=f'modes[{mode_index}].requests',
    )
    for request_index, request in enumerate(requests):
        graphs = as_mappings(
            request.get('graphs'),
            field=f'modes[{mode_index}].requests[{request_index}].graphs',
        )
        for graph_index, graph in enumerate(graphs):
            points = as_sequence(
                graph.get('data'),
                field=(
                    f'modes[{mode_index}].requests[{request_index}]'
                    f'.graphs[{graph_index}].data'
                ),
            )
            for point in points:
                if isinstance(point, (list, tuple)) and point and is_number(point[0]):
                    max_x = max(max_x, float(point[0]))
    return max_x


def normalize_points(
    value: object,
    *,
    point_count: int | None,
    mode_id: object,
    request_url: str,
    graph_title: str,
) -> list[list[Any]]:
    points = as_sequence(value, field='graph data')
    if point_count is not None and len(points) != point_count:
        raise ValueError(
            f'Expected {point_count} points, got {len(points)}: '
            f'mode={mode_id}, request={request_url}, graph={graph_title}',
        )

    normalized: list[list[Any]] = []
    for point_index, point in enumerate(points):
        if not isinstance(point, (list, tuple)) or len(point) != GRAPH_POINT_SIZE:
            raise ValueError(
                'Each point must have the format [x, y, value]: '
                f'mode={mode_id}, request={request_url}, '
                f'graph={graph_title}, point={point_index}',
            )
        x, y, actual_value = point
        if not is_number(x) or not is_number(y):
            raise ValueError(
                f'x and y must be finite numbers: '
                f'graph={graph_title}, point={point_index}',
            )
        normalized.append([x, y, actual_value])
    return normalized


def build_comparison_data(
    source_modes: Sequence[ReportMapping],
    *,
    point_count: int | None,
) -> dict[str, Any]:
    mode_widths = [
        mode_width(mode, mode_index=index) for index, mode in enumerate(source_modes)
    ]
    segment_width = max(mode_widths, default=0.0)
    segment_gap = segment_width * 0.04 if segment_width else 1.0

    comparison_data: list[dict[str, Any]] = []
    modes: list[dict[str, Any]] = []
    compare_modes: list[dict[str, Any]] = []
    request_choices: dict[str, dict[str, str]] = {}
    metric_titles: list[str] = []
    mode_segments: list[dict[str, Any]] = []
    timeline_cursor = 0.0

    for mode_index, source_mode in enumerate(source_modes):
        mode_id = source_mode.get('id', mode_index)
        mode_name = str(source_mode.get('mode', 'UNKNOWN'))
        mode_label = (
            f'Profile {mode_id} · {MODE_LABELS.get(mode_name.upper(), mode_name)}'
        )
        mode_offset = timeline_cursor
        mode_requests: list[dict[str, Any]] = []
        source_requests = as_mappings(
            source_mode.get('requests'),
            field=f'modes[{mode_index}].requests',
        )

        for request_index, source_request in enumerate(source_requests):
            method = str(source_request.get('method', 'UNKNOWN')).upper()
            url = str(source_request.get('url', ''))
            request_label = f'{method} {url}'.strip()
            request_signature = {
                key: source_request.get(key)
                for key in ('params', 'data', 'json_body', 'cookies', 'headers')
                if source_request.get(key) is not None
            }
            signature_json = json.dumps(
                request_signature,
                ensure_ascii=False,
                sort_keys=True,
                default=str,
            )
            request_key = json.dumps(
                [method, url, signature_json],
                ensure_ascii=False,
                separators=(',', ':'),
            )
            if request_key not in request_choices:
                similar_count = sum(
                    choice['base_label'] == request_label
                    for choice in request_choices.values()
                )
                display_label = request_label or f'Request {request_index + 1}'
                if similar_count:
                    display_label = f'{display_label} (variant {similar_count + 1})'
                request_choices[request_key] = {
                    'key': request_key,
                    'label': display_label,
                    'base_label': request_label,
                }

            details = prepare_details(
                {
                    key: value
                    for key, value in source_request.items()
                    if key
                    not in {
                        'id',
                        'url',
                        'method',
                        'graphs',
                        'params',
                        'data',
                        'json_body',
                        'cookies',
                        'headers',
                    }
                },
            )
            options = prepare_details(
                {
                    key: source_request.get(key)
                    for key in ('params', 'data', 'json_body', 'cookies', 'headers')
                    if source_request.get(key) is not None
                },
            )
            graphs: list[dict[str, str]] = []
            source_graphs = as_mappings(
                source_request.get('graphs'),
                field=f'modes[{mode_index}].requests[{request_index}].graphs',
            )
            for graph_index, source_graph in enumerate(source_graphs):
                title = str(source_graph.get('title', f'Graph {graph_index + 1}'))
                points = normalize_points(
                    source_graph.get('data'),
                    point_count=point_count,
                    mode_id=mode_id,
                    request_url=url,
                    graph_title=title,
                )
                if title not in metric_titles:
                    metric_titles.append(title)
                graphs.append({'title': title})
                comparison_data.append(
                    {
                        'title': title,
                        'metric_label': METRIC_LABELS.get(title, title),
                        'mode_index': mode_index,
                        'mode_id': mode_id,
                        'mode_label': mode_label,
                        'method': method,
                        'request_key': request_key,
                        'request_label': request_choices[request_key]['label'],
                        'offset': mode_offset,
                        'local_max': mode_widths[mode_index],
                        'points': [
                            [point[0] + mode_offset, point[1], point[2]]
                            for point in points
                        ],
                    },
                )
            mode_requests.append(
                {
                    'method': method,
                    'url': url,
                    'details': details,
                    'options': options,
                    'graphs': graphs,
                },
            )

        modes.append(
            {
                'id': mode_id,
                'name': mode_name,
                'label': mode_label,
                'settings': prepare_details(source_mode.get('settings')),
                'requests': mode_requests,
            },
        )
        compare_modes.append(
            {
                'index': mode_index,
                'id': mode_id,
                'label': mode_label,
            },
        )
        mode_segments.append(
            {
                'mode_index': mode_index,
                'label': mode_label,
                'start': mode_offset,
                'end': mode_offset + mode_widths[mode_index],
            },
        )
        timeline_cursor += mode_widths[mode_index] + segment_gap

    comparison_data.append({'mode_segments': mode_segments})
    metric_choices = [
        {'key': title, 'label': METRIC_LABELS.get(title, title)}
        for title in metric_titles
    ]
    request_total = sum(len(mode['requests']) for mode in modes)
    return {
        'comparison_data': comparison_data,
        'modes': modes,
        'compare_modes': compare_modes,
        'request_choices': list(request_choices.values()),
        'metric_choices': metric_choices,
        'mode_segments': mode_segments,
        'request_total': request_total,
    }


def numeric_pair(
    values: Sequence[int | float] | None,
    *,
    field: str,
) -> list[float] | None:
    if values is None:
        return None
    if len(values) != RANGE_SIZE or not all(is_number(value) for value in values):
        raise ValueError(f'{field} must contain exactly two finite numbers')
    return [float(value) for value in values]


def render_report(
    data: Mapping[str, Any],
    output_path: str | Path = 'report.html',
    *,
    point_count: int | None = None,
    x_title: str = 'Time, s',
    x_type: str = 'linear',
    x_range: Sequence[int | float] | None = None,
    x_tickvals: Sequence[int | float] | None = None,
    x_ticktext: Sequence[str] | None = None,
    y_titles: Mapping[str, str] | None = None,
    y_ranges: Mapping[str, Sequence[int | float]] | None = None,
) -> Path:
    if not isinstance(data, Mapping):
        raise TypeError('data must be an object')
    if point_count is not None and point_count < 0:
        raise ValueError('point_count cannot be negative')
    if x_type not in {'linear', 'log'}:
        raise ValueError("x_type must be either 'linear' or 'log'")

    summary_value = data.get('summary')
    summary = (
        as_mapping(summary_value, field='summary') if summary_value is not None else {}
    )
    all_settings = as_mappings(
        data.get('settings'),
        field='settings',
        allow_single=True,
    )
    source_modes = as_mappings(data.get('modes'), field='modes')

    summary_metrics: list[dict[str, str]] = []
    for key, label, kind in SUMMARY_FIELDS:
        if key not in summary:
            continue
        value = summary[key]
        if is_number(value):
            numeric_value = float(value)
            if kind == 'count':
                display = format_number(numeric_value, 0)
            elif kind == 'rps':
                display = f'{format_number(numeric_value, 1)} req/s'
            elif kind == 'latency':
                display = f'{format_number(numeric_value * 1000, 1)} ms'
            elif kind in {'error', 'timeout'}:
                display = format_percent(numeric_value)
            else:
                display = f'{format_number(numeric_value, 2)} s'
        else:
            display = display_value(value)

        tone = ''
        if kind == 'error' and is_number(value) and value > 0:
            tone = 'danger'
        elif kind == 'timeout' and is_number(value) and value > 0:
            tone = 'warning'
        summary_metrics.append({'label': label, 'value': display, 'tone': tone})

    status_metrics = [
        {'label': label, 'value': format_percent(float(summary[key]))}
        for key, label in STATUS_FIELDS
        if is_number(summary.get(key))
    ]
    prepared_settings = [
        {
            'id': settings.get('id', index + 1),
            'items': prepare_details(settings),
        }
        for index, settings in enumerate(all_settings)
    ]
    target_label = 'Not specified'
    for settings in all_settings:
        if settings.get('base_url'):
            target_label = str(settings['base_url'])
            break

    comparison = build_comparison_data(
        source_modes,
        point_count=point_count,
    )
    mode_count = len(comparison['modes'])
    request_total = comparison['request_total']
    context = {
        'summary': summary,
        'summary_metrics': summary_metrics,
        'status_metrics': status_metrics,
        'target_label': target_label,
        'request_total': request_total,
        'request_word': 'request' if request_total == 1 else 'requests',
        'mode_count': mode_count,
        'mode_word': 'load profile' if mode_count == 1 else 'load profiles',
        'profile_word': 'profile' if len(prepared_settings) == 1 else 'profiles',
        'all_settings': prepared_settings,
        'modes': comparison['modes'],
        'comparison_data': comparison['comparison_data'],
        'compare_modes': comparison['compare_modes'],
        'request_choices': comparison['request_choices'],
        'compare_metrics': comparison['metric_choices'],
        'x_settings': {
            'title': x_title,
            'type': x_type,
            'range': numeric_pair(x_range, field='x_range'),
            'tickvals': list(x_tickvals) if x_tickvals is not None else None,
            'ticktext': list(x_ticktext) if x_ticktext is not None else None,
        },
        'y_titles': dict(y_titles or {}),
        'y_ranges': {
            key: numeric_pair(values, field=f'y_ranges[{key!r}]')
            for key, values in (y_ranges or {}).items()
        },
    }
    html = TEMPLATE.render(**context)
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding='utf-8')
    return path
