import json
import sqlite3
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

if TYPE_CHECKING:
    from types import MethodType

    from kartofel.types import Graph, GraphHandler, RequestId

read_settings_sql = """
SELECT * FROM settings;
"""

read_summary_sql = """
SELECT
    COALESCE(
        (MAX(end) - MIN(start)) / 1000000000.0,
        0
    ) AS duration,
    COUNT(*) AS requests_count,
    COALESCE(
        COUNT(*) * 1000000000.0 /
        NULLIF(MAX(end) - MIN(start), 0),
        0
    ) AS rps,
    COALESCE(
        AVG(
            CASE
                WHEN is_error = 0
                    AND is_timeout = 0
                    AND end IS NOT NULL
                THEN (end - start) / 1000000000.0
            END
        ),
        0
    ) AS latency,
    COALESCE(
        AVG(is_error * 1.0),
        0
    ) AS error_rate,
    COALESCE(
        AVG(is_timeout * 1.0),
        0
    ) AS timeout_rate,
    COALESCE(
        SUM(CASE
            WHEN is_error = 0
                AND is_timeout = 0
                AND status BETWEEN 100 AND 199
            THEN 1 ELSE 0
        END) * 1.0 /
        NULLIF(SUM(CASE
            WHEN is_error = 0 AND is_timeout = 0
            THEN 1 ELSE 0
        END), 0),
        0
    ) AS "1xx_rate",
    COALESCE(
        SUM(CASE
            WHEN is_error = 0
                AND is_timeout = 0
                AND status BETWEEN 200 AND 299
            THEN 1 ELSE 0
        END) * 1.0 /
        NULLIF(SUM(CASE
            WHEN is_error = 0 AND is_timeout = 0
            THEN 1 ELSE 0
        END), 0),
        0
    ) AS "2xx_rate",
    COALESCE(
        SUM(CASE
            WHEN is_error = 0
                AND is_timeout = 0
                AND status BETWEEN 300 AND 399
            THEN 1 ELSE 0
        END) * 1.0 /
        NULLIF(SUM(CASE
            WHEN is_error = 0 AND is_timeout = 0
            THEN 1 ELSE 0
        END), 0),
        0
    ) AS "3xx_rate",
    COALESCE(
        SUM(CASE
            WHEN is_error = 0
                AND is_timeout = 0
                AND status BETWEEN 400 AND 499
            THEN 1 ELSE 0
        END) * 1.0 /
        NULLIF(SUM(CASE
            WHEN is_error = 0 AND is_timeout = 0
            THEN 1 ELSE 0
        END), 0),
        0
    ) AS "4xx_rate",
    COALESCE(
        SUM(CASE
            WHEN is_error = 0
                AND is_timeout = 0
                AND status BETWEEN 500 AND 599
            THEN 1 ELSE 0
        END) * 1.0 /
        NULLIF(SUM(CASE
            WHEN is_error = 0 AND is_timeout = 0
            THEN 1 ELSE 0
        END), 0),
        0
    ) AS "5xx_rate"
FROM request_records;
"""

read_modes_sql = """
SELECT
    m.id AS mode_id,
    m.mode,
    m.settings AS mode_settings,
    r.id AS request_id,
    r.url,
    r.method,
    r.params,
    r.data,
    r.json_body,
    r.cookies,
    r.headers,
    r.weight
FROM modes AS m
LEFT JOIN requests AS r ON r.mode_id = m.id
ORDER BY m.id, r.id;
"""

responses_graph_sql = """
WITH RECURSIVE
b AS (
    SELECT start, end, is_error, is_timeout
    FROM request_records WHERE r_id = ?
),
bounds AS (
    SELECT MIN(start) t0, MAX(COALESCE(end,start)) t1,
        MAX(1, ?) n FROM b
),
slots(i) AS (
    SELECT 0 UNION ALL SELECT i+1 FROM slots, bounds WHERE i+1<n
),
buckets AS (
    SELECT CASE WHEN t1<=t0 THEN 0 ELSE
        MIN(CAST(1.0*(start-t0)*n/(t1-t0) AS INT),n-1)
        END i, end, is_error, is_timeout
    FROM b CROSS JOIN bounds
),
agg AS (
    SELECT slots.i, COUNT(CASE WHEN buckets.end IS NOT NULL
        AND is_error=0 AND is_timeout=0 THEN 1 END) v,
        t0,t1,n
    FROM slots CROSS JOIN bounds
    LEFT JOIN buckets ON buckets.i=slots.i GROUP BY slots.i
),
norm AS (SELECT *,MAX(v) OVER() mx FROM agg)
SELECT CASE WHEN t1>t0 THEN ROUND((i+0.5)*(t1-t0)/n/1e9,3)
            ELSE 0 END,
    CASE WHEN mx>0 THEN ROUND(v*100.0/mx,2) ELSE 0 END,
    v FROM norm ORDER BY i
"""

rps_graph_sql = """
WITH RECURSIVE
b AS (
    SELECT start, end
    FROM request_records WHERE r_id = ?
),
bounds AS (
    SELECT MIN(start) t0, MAX(COALESCE(end, start)) t1,
        MAX(1, ?) n FROM b
),
slots(i) AS (
    SELECT 0
    UNION ALL SELECT i+1 FROM slots, bounds WHERE i+1 < n
),
buckets AS (
    SELECT CASE WHEN t1 <= t0 THEN 0 ELSE
        MIN(CAST(1.0*(start-t0)*n/(t1-t0) AS INT), n-1)
        END i
    FROM b CROSS JOIN bounds
),
agg AS (
    SELECT slots.i,
        CASE WHEN t1 > t0
                THEN COUNT(buckets.i)*1e9*n/(t1-t0)
                ELSE 0 END v,
        t0, t1, n
    FROM slots CROSS JOIN bounds
    LEFT JOIN buckets ON buckets.i = slots.i
    GROUP BY slots.i
),
norm AS (
    SELECT *, MAX(v) OVER () mx FROM agg
)
SELECT
    CASE WHEN t1 > t0
        THEN ROUND((i+0.5)*(t1-t0)/n/1e9, 3)
        ELSE 0 END,
    CASE WHEN mx > 0 THEN ROUND(v*100.0/mx, 2) ELSE 0 END,
    ROUND(v, 3)
FROM norm ORDER BY i
"""

latency_graph_sql = """
WITH RECURSIVE
b AS (
    SELECT start,end,is_error,is_timeout
    FROM request_records WHERE r_id=?
),
bounds AS (
    SELECT MIN(start) t0,MAX(COALESCE(end,start)) t1,
        MAX(1,?) n FROM b
),
slots(i) AS (
    SELECT 0 UNION ALL SELECT i+1 FROM slots,bounds WHERE i+1<n
),
buckets AS (
    SELECT CASE WHEN t1<=t0 THEN 0 ELSE
        MIN(CAST(1.0*(start-t0)*n/(t1-t0) AS INT),n-1)
        END i, start,end,is_error,is_timeout
    FROM b CROSS JOIN bounds
),
agg AS (
    SELECT
        slots.i,
        COALESCE(
            AVG(
                CASE
                    WHEN buckets.end IS NOT NULL
                    AND buckets.is_error = 0
                    AND buckets.is_timeout = 0
                    THEN (buckets.end - buckets.start) / 1e6
                END
            ),
            0
        ) AS v,
        bounds.t0 AS t0,
        bounds.t1 AS t1,
        bounds.n AS n
    FROM slots
    CROSS JOIN bounds
    LEFT JOIN buckets ON buckets.i = slots.i
    GROUP BY slots.i
),
norm AS (SELECT *,MAX(v) OVER() mx FROM agg)
SELECT CASE WHEN t1>t0 THEN ROUND((i+0.5)*(t1-t0)/n/1e9,3)
            ELSE 0 END,
    CASE WHEN mx>0 THEN ROUND(v*100.0/mx,2) ELSE 0 END,
    ROUND(v,3) FROM norm ORDER BY i
"""

def _event_graph_sql(event_time: str, event_flag: str) -> str:
    """Build a per-request count graph binned by the chosen request timestamp."""
    return f"""
WITH RECURSIVE
b AS (
    SELECT {event_time} AS event_time, {event_flag} AS event_flag
    FROM request_records
    WHERE r_id = ?
),
bounds AS (
    SELECT MIN(event_time) AS t0, MAX(event_time) AS t1, MAX(1, ?) AS n
    FROM b
),
slots(i) AS (
    SELECT 0
    UNION ALL
    SELECT i + 1 FROM slots, bounds WHERE i + 1 < n
),
buckets AS (
    SELECT
        CASE WHEN t1 <= t0 THEN 0 ELSE
            MIN(CAST(1.0 * (event_time - t0) * n / (t1 - t0) AS INT), n - 1)
        END AS i,
        event_flag
    FROM b CROSS JOIN bounds
),
agg AS (
    SELECT slots.i, COALESCE(SUM(event_flag), 0) AS v, t0, t1, n
    FROM slots CROSS JOIN bounds
    LEFT JOIN buckets ON buckets.i = slots.i
    GROUP BY slots.i
),
norm AS (SELECT *, MAX(v) OVER () AS mx FROM agg)
SELECT
    CASE WHEN t1 > t0 THEN ROUND((i + 0.5) * (t1 - t0) / n / 1e9, 3)
         ELSE 0 END,
    CASE WHEN mx > 0 THEN ROUND(v * 100.0 / mx, 2) ELSE 0 END,
    v
FROM norm
ORDER BY i
"""


errors_graph_sql = _event_graph_sql("start", "is_error")
# Failed requests can have no end timestamp; place those at their start time.
errors_end_graph_sql = _event_graph_sql("COALESCE(end, start)", "is_error")
timeouts_graph_sql = _event_graph_sql("start", "is_timeout")
timeouts_end_graph_sql = _event_graph_sql("COALESCE(end, start)", "is_timeout")

http1xx_graph_sql = """
WITH RECURSIVE
b AS (SELECT start,end,is_error,is_timeout,status
    FROM request_records WHERE r_id=?),
bounds AS (
    SELECT MIN(start) t0,MAX(COALESCE(end,start)) t1,
        MAX(1,?) n FROM b
),
slots(i) AS (
    SELECT 0 UNION ALL SELECT i+1 FROM slots,bounds WHERE i+1<n
),
buckets AS (
    SELECT CASE WHEN t1<=t0 THEN 0 ELSE
        MIN(CAST(1.0*(start-t0)*n/(t1-t0) AS INT),n-1)
        END i,* FROM b CROSS JOIN bounds
),
agg AS (
    SELECT
        slots.i,
        COALESCE(
            SUM(
                CASE
                    WHEN buckets.is_error = 0
                    AND buckets.is_timeout = 0
                    AND buckets.status BETWEEN 100 AND 199
                    THEN 1
                    ELSE 0
                END
            ),
            0
        ) AS v,
        bounds.t0 AS t0,
        bounds.t1 AS t1,
        bounds.n AS n
    FROM slots
    CROSS JOIN bounds
    LEFT JOIN buckets ON buckets.i = slots.i
    GROUP BY slots.i
),
norm AS (SELECT *,MAX(v) OVER() mx FROM agg)
SELECT CASE WHEN t1>t0 THEN ROUND((i+0.5)*(t1-t0)/n/1e9,3)
            ELSE 0 END,
    CASE WHEN mx>0 THEN ROUND(v*100.0/mx,2) ELSE 0 END,
    v FROM norm ORDER BY i
"""

http2xx_graph_sql = """
WITH RECURSIVE
b AS (
    SELECT start, end, is_error, is_timeout, status
    FROM request_records
    WHERE r_id = ?
),
bounds AS (
    SELECT
        MIN(start) AS t0,
        MAX(COALESCE(end, start)) AS t1,
        MAX(1, ?) AS n
    FROM b
),
slots(i) AS (
    SELECT 0
    UNION ALL
    SELECT slots.i + 1
    FROM slots, bounds
    WHERE slots.i + 1 < bounds.n
),
buckets AS (
    SELECT
        CASE
            WHEN bounds.t1 <= bounds.t0 THEN 0
            ELSE MIN(
                CAST(
                    1.0 * (b.start - bounds.t0) * bounds.n
                    / (bounds.t1 - bounds.t0) AS INT
                ),
                bounds.n - 1
            )
        END AS i,
        b.is_error,
        b.is_timeout,
        b.status
    FROM b
    CROSS JOIN bounds
),
agg AS (
    SELECT
        slots.i,
        COALESCE(SUM(
            CASE
                WHEN buckets.is_error = 0
                AND buckets.is_timeout = 0
                AND buckets.status BETWEEN 200 AND 299
                THEN 1
                ELSE 0
            END
        ), 0) AS v,
        bounds.t0 AS t0,
        bounds.t1 AS t1,
        bounds.n AS n
    FROM slots
    CROSS JOIN bounds
    LEFT JOIN buckets ON buckets.i = slots.i
    GROUP BY slots.i
),
norm AS (
    SELECT agg.*, MAX(agg.v) OVER () AS mx
    FROM agg
)
SELECT
    CASE
        WHEN norm.t1 > norm.t0
        THEN ROUND(
            (norm.i + 0.5) * (norm.t1 - norm.t0)
            / norm.n / 1e9, 3
        )
        ELSE 0
    END,
    CASE
        WHEN norm.mx > 0
        THEN ROUND(norm.v * 100.0 / norm.mx, 2)
        ELSE 0
    END,
    norm.v
FROM norm
ORDER BY norm.i
"""

http3xx_graph_sql = """
WITH RECURSIVE
b AS (
    SELECT start, end, is_error, is_timeout, status
    FROM request_records
    WHERE r_id = ?
),
bounds AS (
    SELECT
        MIN(start) AS t0,
        MAX(COALESCE(end, start)) AS t1,
        MAX(1, ?) AS n
    FROM b
),
slots(i) AS (
    SELECT 0
    UNION ALL
    SELECT slots.i + 1
    FROM slots, bounds
    WHERE slots.i + 1 < bounds.n
),
buckets AS (
    SELECT
        CASE
            WHEN bounds.t1 <= bounds.t0 THEN 0
            ELSE MIN(
                CAST(
                    1.0 * (b.start - bounds.t0) * bounds.n
                    / (bounds.t1 - bounds.t0) AS INT
                ),
                bounds.n - 1
            )
        END AS i,
        b.is_error,
        b.is_timeout,
        b.status
    FROM b
    CROSS JOIN bounds
),
agg AS (
    SELECT
        slots.i,
        COALESCE(SUM(
            CASE
                WHEN buckets.is_error = 0
                AND buckets.is_timeout = 0
                AND buckets.status BETWEEN 300 AND 399
                THEN 1
                ELSE 0
            END
        ), 0) AS v,
        bounds.t0 AS t0,
        bounds.t1 AS t1,
        bounds.n AS n
    FROM slots
    CROSS JOIN bounds
    LEFT JOIN buckets ON buckets.i = slots.i
    GROUP BY slots.i
),
norm AS (
    SELECT agg.*, MAX(agg.v) OVER () AS mx
    FROM agg
)
SELECT
    CASE
        WHEN norm.t1 > norm.t0
        THEN ROUND(
            (norm.i + 0.5) * (norm.t1 - norm.t0)
            / norm.n / 1e9, 3
        )
        ELSE 0
    END,
    CASE
        WHEN norm.mx > 0
        THEN ROUND(norm.v * 100.0 / norm.mx, 2)
        ELSE 0
    END,
    norm.v
FROM norm
ORDER BY norm.i
"""

http4xx_graph_sql = """
WITH RECURSIVE
b AS (
    SELECT start, end, is_error, is_timeout, status
    FROM request_records
    WHERE r_id = ?
),
bounds AS (
    SELECT
        MIN(start) AS t0,
        MAX(COALESCE(end, start)) AS t1,
        MAX(1, ?) AS n
    FROM b
),
slots(i) AS (
    SELECT 0
    UNION ALL
    SELECT slots.i + 1
    FROM slots, bounds
    WHERE slots.i + 1 < bounds.n
),
buckets AS (
    SELECT
        CASE
            WHEN bounds.t1 <= bounds.t0 THEN 0
            ELSE MIN(
                CAST(
                    1.0 * (b.start - bounds.t0) * bounds.n
                    / (bounds.t1 - bounds.t0) AS INT
                ),
                bounds.n - 1
            )
        END AS i,
        b.is_error,
        b.is_timeout,
        b.status
    FROM b
    CROSS JOIN bounds
),
agg AS (
    SELECT
        slots.i,
        COALESCE(SUM(
            CASE
                WHEN buckets.is_error = 0
                AND buckets.is_timeout = 0
                AND buckets.status BETWEEN 400 AND 499
                THEN 1
                ELSE 0
            END
        ), 0) AS v,
        bounds.t0 AS t0,
        bounds.t1 AS t1,
        bounds.n AS n
    FROM slots
    CROSS JOIN bounds
    LEFT JOIN buckets ON buckets.i = slots.i
    GROUP BY slots.i
),
norm AS (
    SELECT agg.*, MAX(agg.v) OVER () AS mx
    FROM agg
)
SELECT
    CASE
        WHEN norm.t1 > norm.t0
        THEN ROUND(
            (norm.i + 0.5) * (norm.t1 - norm.t0)
            / norm.n / 1e9, 3
        )
        ELSE 0
    END,
    CASE
        WHEN norm.mx > 0
        THEN ROUND(norm.v * 100.0 / norm.mx, 2)
        ELSE 0
    END,
    norm.v
FROM norm
ORDER BY norm.i
"""

http5xx_graph_sql = """
WITH RECURSIVE
b AS (
    SELECT start, end, is_error, is_timeout, status
    FROM request_records
    WHERE r_id = ?
),
bounds AS (
    SELECT
        MIN(start) AS t0,
        MAX(COALESCE(end, start)) AS t1,
        MAX(1, ?) AS n
    FROM b
),
slots(i) AS (
    SELECT 0
    UNION ALL
    SELECT slots.i + 1
    FROM slots, bounds
    WHERE slots.i + 1 < bounds.n
),
buckets AS (
    SELECT
        CASE
            WHEN bounds.t1 <= bounds.t0 THEN 0
            ELSE MIN(
                CAST(
                    1.0 * (b.start - bounds.t0) * bounds.n
                    / (bounds.t1 - bounds.t0) AS INT
                ),
                bounds.n - 1
            )
        END AS i,
        b.is_error,
        b.is_timeout,
        b.status
    FROM b
    CROSS JOIN bounds
),
agg AS (
    SELECT
        slots.i,
        COALESCE(SUM(
            CASE
                WHEN buckets.is_error = 0
                AND buckets.is_timeout = 0
                AND buckets.status BETWEEN 500 AND 599
                THEN 1
                ELSE 0
            END
        ), 0) AS v,
        bounds.t0 AS t0,
        bounds.t1 AS t1,
        bounds.n AS n
    FROM slots
    CROSS JOIN bounds
    LEFT JOIN buckets ON buckets.i = slots.i
    GROUP BY slots.i
),
norm AS (
    SELECT agg.*, MAX(agg.v) OVER () AS mx
    FROM agg
)
SELECT
    CASE
        WHEN norm.t1 > norm.t0
        THEN ROUND(
            (norm.i + 0.5) * (norm.t1 - norm.t0)
            / norm.n / 1e9, 3
        )
        ELSE 0
    END,
    CASE
        WHEN norm.mx > 0
        THEN ROUND(norm.v * 100.0 / norm.mx, 2)
        ELSE 0
    END,
    norm.v
FROM norm
ORDER BY norm.i
"""


class KartofelReportSettings(BaseModel):
    db_path: str
    output_dir: str = ''
    save_json: bool = False
    json_name: str | None = None
    json_encoding: str = 'utf-8'
    file_name: str | None = None
    x_step_count_per_mode: float = 20


class BaseKartofelReport(ABC):

    @abstractmethod
    def __init__(self, settings: KartofelReportSettings) -> None:
        ...

    @abstractmethod
    def make_report(
        self,
        graph_handlers: list[MethodType] | None = None,
        clear_json: bool = True,
    ) -> None:
        ...


class KartofelReport:

    def __init__(self, settings: KartofelReportSettings) -> None:
        self.settings = settings
        self.graph_handlers: list[GraphHandler] = [
            self.get_rps_graph,
            self.get_responses_graph,
            self.get_latency_graph,
            self.get_errors_graph,
            self.get_errors_end_graph,
            self.get_timeouts_graph,
            self.get_timeouts_end_graph,
            self.get_1xx_graph,
            self.get_2xx_graph,
            self.get_3xx_graph,
            self.get_4xx_graph,
            self.get_5xx_graph,
        ]
        self.db_file_name = Path(self.settings.db_path).stem
        self.json = {}

    def make_report(
        self,
        graph_handlers: list[GraphHandler] | None = None,
        clear_json: bool = True,
    ) -> None:
        if clear_json:
            self.json = {}

        self.connect()

        try:
            self.add_settings()
            self.add_summary()
            self.add_modes(graph_handlers)
            if self.settings.save_json:
                self.save_json()

        finally:
            self.close()

    def connect(self) -> None:
        self.conn = sqlite3.connect(
            database=self.settings.db_path,
        )
        self.conn.row_factory = sqlite3.Row

    def close(self) -> None:
        self.conn.close()

    def save_json(self) -> None:
        output_dir = Path(self.settings.output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        json_name = self.settings.json_name or f'{self.db_file_name}.json'
        file_path = output_dir / json_name
        with file_path.open('w', encoding=self.settings.json_encoding) as file:
            json.dump(
                self.json,
                file,
                ensure_ascii=False,
                indent=4,
            )

    def add_settings(self) -> None:
        cursor = self.conn.execute(read_settings_sql)
        self.json['settings'] = [dict(row) for row in cursor.fetchall()]

    def add_summary(self) -> None:
        row = self.conn.execute(read_summary_sql).fetchone()
        columns = [
            column[0] for column in self.conn.execute(read_summary_sql).description
        ]
        self.json['summary'] = dict(zip(columns, row, strict=False))

    def add_modes(self, graph_handlers: list[GraphHandler] | None = None) -> None:
        rows = self.conn.execute(read_modes_sql).fetchall()
        modes = {}
        for row in rows:
            (
                mode_id,
                mode,
                mode_settings,
                request_id,
                url,
                method,
                params,
                data,
                json_body,
                cookies,
                headers,
                weight,
            ) = row
            if mode_id not in modes:
                modes[mode_id] = {
                    'id': mode_id,
                    'mode': mode,
                    'settings': json.loads(mode_settings),
                    'requests': [],
                }
            if request_id is not None:
                modes[mode_id]['requests'].append({
                    'id': request_id,
                    'url': url,
                    'method': method,
                    'params': json.loads(params) if params else None,
                    'data': json.loads(data) if data else None,
                    'json_body': json.loads(json_body) if json_body else None,
                    'cookies': json.loads(cookies) if cookies else None,
                    'headers': json.loads(headers) if headers else None,
                    'weight': weight,
                    'graphs': self.get_graphs(request_id, graph_handlers),
                })
        self.json['modes'] = list(modes.values())

    def get_graphs(
        self,
        request_id: RequestId,
        graph_handlers: list[GraphHandler] | None = None,
    ) -> list[Graph]:
        if not graph_handlers:
            graph_handlers = self.graph_handlers
        graphs = []
        for handler in graph_handlers:
            graphs.append(handler(request_id))
        return graphs

    def get_rps_graph(
        self, request_id: RequestId, title: str = 'RPS',
    ) -> Graph:
        data = self.conn.execute(
            rps_graph_sql, (request_id, self.settings.x_step_count_per_mode),
        ).fetchall()
        return {'title': title, 'data': [list(row) for row in data]}

    def get_responses_graph(
        self, request_id: RequestId, title: str = 'Responses received',
    ) -> Graph:
        data = self.conn.execute(
            responses_graph_sql, (request_id, self.settings.x_step_count_per_mode),
        ).fetchall()
        return {'title': title, 'data': [list(row) for row in data]}

    def get_latency_graph(
        self, request_id: RequestId, title: str = 'Latency',
    ) -> Graph:
        data = self.conn.execute(
            latency_graph_sql, (request_id, self.settings.x_step_count_per_mode),
        ).fetchall()
        return {'title': title, 'data': [list(row) for row in data]}

    def get_errors_graph(
        self,
        request_id: RequestId,
        title: str = 'Errors by request start',
    ) -> Graph:
        data = self.conn.execute(
            errors_graph_sql, (request_id, self.settings.x_step_count_per_mode),
        ).fetchall()
        return {'title': title, 'data': [list(row) for row in data]}

    def get_errors_end_graph(
        self,
        request_id: RequestId,
        title: str = 'Errors by request end',
    ) -> Graph:
        data = self.conn.execute(
            errors_end_graph_sql,
            (request_id, self.settings.x_step_count_per_mode),
        ).fetchall()
        return {'title': title, 'data': [list(row) for row in data]}

    def get_timeouts_graph(
        self,
        request_id: RequestId,
        title: str = 'Timeouts by request start',
    ) -> Graph:
        data = self.conn.execute(
            timeouts_graph_sql, (request_id, self.settings.x_step_count_per_mode),
        ).fetchall()
        return {'title': title, 'data': [list(row) for row in data]}

    def get_timeouts_end_graph(
        self,
        request_id: RequestId,
        title: str = 'Timeouts by request end',
    ) -> Graph:
        data = self.conn.execute(
            timeouts_end_graph_sql,
            (request_id, self.settings.x_step_count_per_mode),
        ).fetchall()
        return {'title': title, 'data': [list(row) for row in data]}

    def get_1xx_graph(
        self, request_id: RequestId, title: str = '1xx HTTP status codes',
    ) -> Graph:
        data = self.conn.execute(
            http1xx_graph_sql, (request_id, self.settings.x_step_count_per_mode),
        ).fetchall()
        return {'title': title, 'data': [list(row) for row in data]}

    def get_2xx_graph(
        self,
        request_id: RequestId,
        title: str = '2xx HTTP status codes',
    ) -> Graph:
        data = self.conn.execute(
            http2xx_graph_sql,
            (request_id, self.settings.x_step_count_per_mode),
        ).fetchall()
        return {'title': title, 'data': [list(row) for row in data]}

    def get_3xx_graph(
        self,
        request_id: RequestId,
        title: str = '3xx HTTP status codes',
    ) -> Graph:
        data = self.conn.execute(
            http3xx_graph_sql,
            (request_id, self.settings.x_step_count_per_mode),
        ).fetchall()
        return {'title': title, 'data': [list(row) for row in data]}

    def get_4xx_graph(
        self,
        request_id: RequestId,
        title: str = '4xx HTTP status codes',
    ) -> Graph:
        data = self.conn.execute(
            http4xx_graph_sql,
            (request_id, self.settings.x_step_count_per_mode),
        ).fetchall()
        return {'title': title, 'data': [list(row) for row in data]}

    def get_5xx_graph(
        self,
        request_id: RequestId,
        title: str = '5xx HTTP status codes',
    ) -> Graph:
        data = self.conn.execute(
            http5xx_graph_sql,
            (request_id, self.settings.x_step_count_per_mode),
        ).fetchall()
        return {'title': title, 'data': [list(row) for row in data]}
