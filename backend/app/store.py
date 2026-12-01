"""Durable module records; a write transaction holds its snapshot through validation.
Cross-module associations for patrol, sampling, pollution, and rectification workflows."""
from __future__ import annotations

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS


class Store:
    def __init__(self, db_path: str | None = None):
        if db_path:
            self.path = Path(db_path)
        else:
            self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        if not str(self.path).startswith(":memory:"):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        # 多模块事务：一次提交里同时改核对批、核对项和任务派发，
        # 避免「批次已建、明细没落库」或反过来的半截写入。
        self.active_many = ContextVar("workbench_multi_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS cross_refs (source_module TEXT, source_id INTEGER, "
                "target_module TEXT, target_id INTEGER, ref_type TEXT, PRIMARY KEY (source_module, source_id, target_module, target_id, ref_type))"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )
            # 老库升级：界桩新增了「桩号」「设置位置」和堤上三根桩，只补缺不覆盖已登记数据。
            self._backfill_markers(db)

    @staticmethod
    def _backfill_markers(db) -> None:
        row = db.execute("SELECT records FROM modules WHERE name='marker'").fetchone()
        if row is None:
            return
        rows = json.loads(row[0])
        by_id = {int(item.get("id", 0)): item for item in rows}
        for seed in SEED_ROWS.get("marker", []):
            current = by_id.get(int(seed["id"]))
            if current is None:
                rows.append(dict(seed))
                continue
            for field in ("桩号", "设置位置"):
                if field not in current:
                    current[field] = seed.get(field, "")
        db.execute(
            "UPDATE modules SET records=? WHERE name=?",
            (json.dumps(rows, ensure_ascii=False), "marker"),
        )

    def connect(self):
        db_path = str(self.path)
        if db_path == ":memory:":
            db_path = "file::memory:?cache=shared"
        conn = sqlite3.connect(db_path, timeout=30, uri=db_path.startswith("file:"))
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    @contextmanager
    def edit(self, module):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield db
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
            finally:
                self.active.reset(token)

    @contextmanager
    def edit_many(self, modules):
        """一个事务里读写多个模块；要么全部写入，要么全部回滚。"""
        names = list(dict.fromkeys(modules))
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = {name: self.read(db, name) for name in names}
            token = self.active_many.set((db, records))
            try:
                yield records
                for name, rows in records.items():
                    db.execute(
                        "INSERT INTO modules (name, records) VALUES (?,?) "
                        "ON CONFLICT(name) DO UPDATE SET records=excluded.records",
                        (name, json.dumps(rows, ensure_ascii=False)),
                    )
            finally:
                self.active_many.reset(token)

    def _active_db(self):
        """获取当前事务的 db 连接，若无事务则自动创建。"""
        active = self.active.get()
        if active:
            return active[0]
        many = self.active_many.get()
        if many:
            return many[0]
        return None

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        many = self.active_many.get()
        if many:
            db, records = many
            if module in records:
                return records[module]
            return self.read(db, module)
        active = self.active.get()
        if active:
            db, current, records = active
            return records if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    # ── Cross-module association methods ──

    def link_ref(self, source_module, source_id, target_module, target_id, ref_type):
        """Create a cross-module reference."""
        db = self._active_db()
        if db:
            db.execute(
                "INSERT OR IGNORE INTO cross_refs VALUES (?,?,?,?,?)",
                (source_module, source_id, target_module, target_id, ref_type),
            )
        else:
            with closing(self.connect()) as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO cross_refs VALUES (?,?,?,?,?)",
                    (source_module, source_id, target_module, target_id, ref_type),
                )
                conn.commit()

    def get_refs_from(self, source_module, source_id, ref_type=None):
        """Get targets referenced from a source entry."""
        db = self._active_db()
        if db:
            if ref_type:
                return [
                    {"target_module": r[0], "target_id": r[1], "ref_type": r[2]}
                    for r in db.execute(
                        "SELECT target_module, target_id, ref_type FROM cross_refs WHERE source_module=? AND source_id=? AND ref_type=?",
                        (source_module, source_id, ref_type),
                    ).fetchall()
                ]
            else:
                return [
                    {"target_module": r[0], "target_id": r[1], "ref_type": r[2]}
                    for r in db.execute(
                        "SELECT target_module, target_id, ref_type FROM cross_refs WHERE source_module=? AND source_id=?",
                        (source_module, source_id),
                    ).fetchall()
                ]
        with closing(self.connect()) as conn:
            if ref_type:
                rows = conn.execute(
                    "SELECT target_module, target_id, ref_type FROM cross_refs WHERE source_module=? AND source_id=? AND ref_type=?",
                    (source_module, source_id, ref_type),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT target_module, target_id, ref_type FROM cross_refs WHERE source_module=? AND source_id=?",
                    (source_module, source_id),
                ).fetchall()
        return [
            {"target_module": r[0], "target_id": r[1], "ref_type": r[2]} for r in rows
        ]

    def get_refs_to(self, target_module, target_id, ref_type=None):
        """Get sources that reference a target entry."""
        db = self._active_db()
        if db:
            if ref_type:
                return [
                    {"source_module": r[0], "source_id": r[1], "ref_type": r[2]}
                    for r in db.execute(
                        "SELECT source_module, source_id, ref_type FROM cross_refs WHERE target_module=? AND target_id=? AND ref_type=?",
                        (target_module, target_id, ref_type),
                    ).fetchall()
                ]
            else:
                return [
                    {"source_module": r[0], "source_id": r[1], "ref_type": r[2]}
                    for r in db.execute(
                        "SELECT source_module, source_id, ref_type FROM cross_refs WHERE target_module=? AND target_id=?",
                        (target_module, target_id),
                    ).fetchall()
                ]
        with closing(self.connect()) as conn:
            if ref_type:
                rows = conn.execute(
                    "SELECT source_module, source_id, ref_type FROM cross_refs WHERE target_module=? AND target_id=? AND ref_type=?",
                    (target_module, target_id, ref_type),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT source_module, source_id, ref_type FROM cross_refs WHERE target_module=? AND target_id=?",
                    (target_module, target_id),
                ).fetchall()
        return [
            {"source_module": r[0], "source_id": r[1], "ref_type": r[2]} for r in rows
        ]

    def auto_generate_dispatch(self, patrol_route_id):
        """Automatically generate dispatch tasks from a patrol route plan."""
        task = self._next_dispatch(self.find("patrol_route", patrol_route_id))
        if task is None:
            return None
        db = self._active_db()
        if db:
            # 在活跃事务中操作
            dispatch_rows = self.read(db, "dispatch")
            new_id = max((int(r.get("id", 0)) for r in dispatch_rows), default=0) + 1
            task["id"] = new_id
            task["登记编号"] = f"DISP-{new_id:04d}"
            dispatch_rows.append(task)
            db.execute(
                "UPDATE modules SET records=? WHERE name=?",
                (json.dumps(dispatch_rows, ensure_ascii=False), "dispatch"),
            )
            db.execute(
                "INSERT OR IGNORE INTO cross_refs VALUES (?,?,?,?,?)",
                ("patrol_route", patrol_route_id, "dispatch", new_id, "auto_generate"),
            )
            return task
        else:
            with closing(self.connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                dispatch_rows = self.read(conn, "dispatch")
                new_id = max((int(r.get("id", 0)) for r in dispatch_rows), default=0) + 1
                task["id"] = new_id
                task["登记编号"] = f"DISP-{new_id:04d}"
                dispatch_rows.append(task)
                conn.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(dispatch_rows, ensure_ascii=False), "dispatch"),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO cross_refs VALUES (?,?,?,?,?)",
                    ("patrol_route", patrol_route_id, "dispatch", new_id, "auto_generate"),
                )
                return task

    @staticmethod
    def _next_dispatch(route):
        """按路线生成新任务单的半成品（id 由调用方在事务内补齐）。"""
        if route is None:
            return None
        return {
            "id": None,
            "status": "草稿",
            "pending": True,
            "abnormal": False,
            "任务内容": f"巡护任务：{route.get('路线名称', '')}",
            "指派人员": route.get("负责人", ""),
            "执行时段": route.get("巡护频次", ""),
            "完成状态": "待执行",
            "登记编号": "",
            "负责人": route.get("负责人", ""),
            "生效版本": "v1.0",
            "备注说明": f"由巡护路线「{route.get('路线名称', '')}」自动生成",
        }

    def create_rectify_from_pollution(self, pollution_id):
        """Create a rectification order linked to a pollution event."""
        event = self.find("pollution", pollution_id)
        if event is None:
            return None
        db = self._active_db()
        if db:
            rectify_rows = self.read(db, "rectify")
            new_id = max((int(r.get("id", 0)) for r in rectify_rows), default=0) + 1
            rectify = self._build_rectify(new_id, event, pollution_id)
            rectify_rows.append(rectify)
            db.execute(
                "UPDATE modules SET records=? WHERE name=?",
                (json.dumps(rectify_rows, ensure_ascii=False), "rectify"),
            )
            db.execute(
                "INSERT OR IGNORE INTO cross_refs VALUES (?,?,?,?,?)",
                ("pollution", pollution_id, "rectify", new_id, "auto_rectify"),
            )
            return rectify
        else:
            with closing(self.connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                rectify_rows = self.read(conn, "rectify")
                new_id = max((int(r.get("id", 0)) for r in rectify_rows), default=0) + 1
                rectify = self._build_rectify(new_id, event, pollution_id)
                rectify_rows.append(rectify)
                conn.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(rectify_rows, ensure_ascii=False), "rectify"),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO cross_refs VALUES (?,?,?,?,?)",
                    ("pollution", pollution_id, "rectify", new_id, "auto_rectify"),
                )
                return rectify

    @staticmethod
    def _build_rectify(new_id, event, pollution_id):
        return {
            "id": new_id,
            "status": "草稿",
            "pending": True,
            "abnormal": False,
            "整改事项": f"污染整治：{event.get('事件描述', '')[:20]}",
            "责任单位": event.get("负责人", ""),
            "整改期限": "2026-12-15",
            "验收结果": "待验收",
            "登记编号": f"RECT-{new_id:04d}",
            "负责人": event.get("负责人", ""),
            "生效版本": "v1.0",
            "备注说明": f"关联污染事件 POLL-{pollution_id:04d}",
        }

    def link_sample_to_route(self, sample_id, route_id):
        """Link a water sample record to a patrol route."""
        return self.link_ref("water_sample", sample_id, "patrol_route", route_id, "sampled_on")

    def link_species_to_route(self, species_id, route_id):
        """Link a species observation to a patrol route."""
        return self.link_ref("species", species_id, "patrol_route", route_id, "observed_on")

    def link_photo_to_sample(self, photo_id, sample_id):
        """Link a photo to a water sample record."""
        return self.link_ref("photo", photo_id, "water_sample", sample_id, "photo_of_sample")

    def link_photo_to_bankline(self, photo_id, bankline_id):
        """Link a photo to a bankline record."""
        return self.link_ref("photo", photo_id, "bankline", bankline_id, "photo_of_bankline")

    def link_marker_to_route(self, marker_id, route_id):
        """Link a marker as waypoint on a patrol route."""
        return self.link_ref("marker", marker_id, "patrol_route", route_id, "waypoint_on")

    def link_marker_check_to_route(self, check_id, route_id):
        """把一条界桩核对回执登记为某趟巡护路线的凭据。"""
        return self.link_ref("marker_check", check_id, "patrol_route", route_id, "check_on")

    def link_marker_check_to_marker(self, check_id, marker_id):
        """核对回执逐条对应桩号。"""
        return self.link_ref("marker_check", check_id, "marker", marker_id, "check_of_marker")

    def link_batch_check_to_route(self, batch_id, route_id):
        """批次交办到某趟巡护。"""
        return self.link_ref("marker_batch", batch_id, "patrol_route", route_id, "batch_on")

    def get_batch_checks(self, batch_id):
        """按桩号顺序取一批核对项。"""
        refs = self.get_refs_from("marker_batch", batch_id, "batch_checks")
        checks = [self.find("marker_check", r["target_id"]) for r in refs]
        return sorted(
            (check for check in checks if check),
            key=lambda check: (str(check.get("桩号", "")), int(check.get("id", 0))),
        )

    def get_route_checks(self, route_id):
        """取一趟巡护下已登记凭据的核对回执（逐条对应桩号）。"""
        refs = self.get_refs_to("patrol_route", route_id, "check_on")
        checks = [self.find("marker_check", r["source_id"]) for r in refs]
        return sorted(
            (check for check in checks if check),
            key=lambda check: (str(check.get("桩号", "")), int(check.get("id", 0))),
        )

    def get_marker_checks(self, marker_id):
        """取某个界桩的全部核对回执，最新的在前。"""
        refs = self.get_refs_to("marker", marker_id, "check_of_marker")
        checks = [self.find("marker_check", r["source_id"]) for r in refs]
        return sorted(
            (check for check in checks if check),
            key=lambda check: int(check.get("id", 0)),
            reverse=True,
        )

    def get_route_samples(self, route_id):
        """Get all water samples for a patrol route."""
        refs = self.get_refs_to("patrol_route", route_id, "sampled_on")
        return [self.find(r["source_module"], r["source_id"]) for r in refs if self.find(r["source_module"], r["source_id"])]

    def get_route_species(self, route_id):
        """Get all species observations for a patrol route."""
        refs = self.get_refs_to("patrol_route", route_id, "observed_on")
        return [self.find(r["source_module"], r["source_id"]) for r in refs if self.find(r["source_module"], r["source_id"])]

    def get_route_waypoints(self, route_id):
        """Get all markers as waypoints on a patrol route."""
        refs = self.get_refs_to("patrol_route", route_id, "waypoint_on")
        return [self.find(r["source_module"], r["source_id"]) for r in refs if self.find(r["source_module"], r["source_id"])]

    def unlink_marker_from_route(self, marker_id, route_id):
        """界桩换线时移除旧路线的途经点关系。"""
        db = self._active_db()
        if db:
            db.execute(
                "DELETE FROM cross_refs WHERE source_module='marker' AND source_id=? "
                "AND target_module='patrol_route' AND target_id=? AND ref_type='waypoint_on'",
                (marker_id, route_id),
            )
        else:
            with closing(self.connect()) as conn, conn:
                conn.execute(
                    "DELETE FROM cross_refs WHERE source_module='marker' AND source_id=? "
                    "AND target_module='patrol_route' AND target_id=? AND ref_type='waypoint_on'",
                    (marker_id, route_id),
                )

    def get_pollution_rectifications(self, pollution_id):
        """Get rectification orders for a pollution event."""
        refs = self.get_refs_from("pollution", pollution_id, "auto_rectify")
        return [self.find(r["target_module"], r["target_id"]) for r in refs if self.find(r["target_module"], r["target_id"])]

    def get_sample_photos(self, sample_id):
        """Get photos linked to a water sample."""
        refs = self.get_refs_to("water_sample", sample_id, "photo_of_sample")
        return [self.find(r["source_module"], r["source_id"]) for r in refs if self.find(r["source_module"], r["source_id"])]

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()