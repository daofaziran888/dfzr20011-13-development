"""批量核对界桩：成组交办、逐条回执、迟到更正、补测与片区校核。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.store import store
from app.services.marker_review import MarkerReviewService, parse_coordinate
from app.services.offline_sync import OfflineSyncService


class MarkerReviewCase(unittest.TestCase):
    """每个用例一份独立数据库，避免核对项编号互相影响。"""

    def setUp(self):
        self._db_path = tempfile.mktemp(suffix=f"_{self.id()}.sqlite3")
        Path(self._db_path).unlink(missing_ok=True)
        os.environ["WORKBENCH_DB"] = self._db_path
        import app.store as sm

        sm.store.path = Path(self._db_path)
        sm.store.__init__()
        self.svc = MarkerReviewService()
        self.sync = OfflineSyncService()

    def tearDown(self):
        Path(self._db_path).unlink(missing_ok=True)

    # ── 工具 ────────────────────────────────────────────
    def _batch(self, route_id=1, points=None, version="v1.2"):
        points = points or [
            {"桩号": "11", "拍摄位置": "防浪墙",
             "拍摄坐标": "N32°39'02\" E117°19'11\"",
             "定位照片": "PHOTO-11A", "现场实测": "桩体牢固"},
            {"桩号": "12"},
            {"桩号": "13"},
        ]
        return self.svc.create_batch(
            route_id=route_id, points=points, operator="张巡护", route_version=version)

    def _check(self, batch_id, stake):
        return next(c for c in store.get_batch_checks(batch_id) if c["桩号"] == stake)

    # ── 用例 ────────────────────────────────────────────
    def test_01_parse_coordinate(self):
        """经纬度支持度分秒和十进制，非法值返回 None。"""
        lat, lon = parse_coordinate("N32°38'12\" E117°15'48\"")
        self.assertAlmostEqual(lat, 32.6367, places=3)
        self.assertAlmostEqual(lon, 117.2633, places=3)
        self.assertEqual(parse_coordinate("32.637, 117.263"), (32.637, 117.263))
        self.assertIsNone(parse_coordinate(""))
        self.assertIsNone(parse_coordinate("坐标待补"))
        self.assertIsNone(parse_coordinate("N95°00'00\" E117°00'00\""))

    def test_02_batch_creates_one_receipt_per_stake(self):
        """成组交办一处一条回执，回执逐条对应桩号。"""
        result = self._batch()
        self.assertTrue(result["ok"])
        batch = result["entry"]
        self.assertEqual(batch["桩号清单"], "11、12、13")
        self.assertEqual(len(result["items"]), 3)
        self.assertEqual([c["桩号"] for c in result["items"]], ["11", "12", "13"])
        self.assertEqual({c["核对批次"] for c in result["items"]}, {batch["批次编号"]})
        for check in result["items"]:
            self.assertEqual(check["路线版次"], "v1.2")
        waypoints = {w["桩号"] for w in store.get_route_waypoints(1)}
        self.assertTrue({"11", "12", "13"}.issubset(waypoints))

    def test_03_first_receipt_confirms_and_keeps_snapshot(self):
        """11 的实拍先到：确认，并留拍摄坐标与当时路线版次。"""
        batch = self._batch()["entry"]
        result = self.svc.submit_check(
            batch_id=batch["id"], stake="11",
            data={"拍摄位置": "防浪墙", "拍摄坐标": "N32°39'02\" E117°19'11\"",
                  "定位照片": "PHOTO-11A"},
        )
        check = result["entry"]
        self.assertEqual(check["status"], "已确认")
        self.assertEqual(check["拍摄坐标"], "N32°39'02\" E117°19'11\"")
        self.assertEqual(check["路线版次"], "v1.2")
        self.assertEqual(check["坐标校验"], "有效")
        self.assertIn(check["登记编号"], [r["回执编号"] for r in self.svc.route_receipts(1)])

    def test_04_duplicate_receipt_returns_original(self):
        """复网后第 11 桩再次到达：返回防浪墙已确认的原条目，不新增、不改写。"""
        batch = self._batch()["entry"]
        first = self.svc.submit_check(
            batch_id=batch["id"], stake="11",
            data={"拍摄位置": "防浪墙", "拍摄坐标": "N32°39'02\" E117°19'11\"",
                  "定位照片": "PHOTO-11A"},
        )["entry"]
        before = len(store.rows("marker_check"))
        again = self.svc.submit_check(
            batch_id=batch["id"], stake="11",
            data={"拍摄位置": "防浪墙", "拍摄坐标": "N32°39'02\" E117°19'11\"",
                  "定位照片": "PHOTO-11B"},
        )
        self.assertFalse(again["created"])
        self.assertEqual(again["entry"]["id"], first["id"])
        self.assertEqual(again["entry"]["拍摄位置"], "防浪墙")
        self.assertEqual(again["entry"]["定位照片"], "PHOTO-11A")
        self.assertEqual(len(store.rows("marker_check")), before)
        self.assertIn("防浪墙确认", again["message"])

    def test_05_late_route_change_spares_confirmed_receipt(self):
        """12 从西堤换到闸北的更正迟到：只影响未确认的 12，11 原样保留。"""
        batch = self._batch()["entry"]
        self.svc.submit_check(
            batch_id=batch["id"], stake="11",
            data={"拍摄位置": "防浪墙", "拍摄坐标": "N32°39'02\" E117°19'11\"",
                  "定位照片": "PHOTO-11A"},
        )
        change = self.svc.request_route_change(
            stake="12", new_position="闸北", new_route_id=1,
            route_version="v1.3", requested_at="2026-11-30 08:00:00",
        )
        self.assertEqual(change["entry"]["原位置"], "西堤")
        self.assertEqual(change["entry"]["新位置"], "闸北")
        self.assertTrue(change["entry"]["迟到"])
        self.assertEqual(store.find("marker", 6)["设置位置"], "闸北")

        eleven = self._check(batch["id"], "11")
        twelve = self._check(batch["id"], "12")
        self.assertEqual(eleven["拍摄位置"], "防浪墙")
        self.assertEqual(eleven["路线版次"], "v1.2")
        self.assertEqual(twelve["应交位置"], "闸北")
        self.assertEqual(twelve["路线版次"], "v1.3")
        self.assertEqual(twelve["status"], "待核对")

    def test_06_missing_photo_keeps_pending_resurvey(self):
        """12 没拍到水闸定位照：留待补测，不进巡护凭据；11 照常计入。"""
        batch = self._batch()["entry"]
        self.svc.submit_check(
            batch_id=batch["id"], stake="11",
            data={"拍摄位置": "防浪墙", "拍摄坐标": "N32°39'02\" E117°19'11\"",
                  "定位照片": "PHOTO-11A"},
        )
        self.svc.request_route_change(stake="12", new_position="闸北", new_route_id=1)
        result = self.svc.submit_check(
            batch_id=batch["id"], stake="12",
            data={"拍摄位置": "闸北", "拍摄坐标": "N32°39'18\" E117°19'40\""},
        )
        check = result["entry"]
        self.assertEqual(check["status"], "待补测")
        self.assertEqual(check["核对结果"], "缺少定位照片")
        self.assertEqual(check["坐标校验"], "有效")
        calibration = self.svc.calibrate(1)
        self.assertEqual({row["桩号"] for row in calibration["verified"]}, {"11"})
        self.assertTrue(any(row["桩号"] == "12" for row in calibration["pending_resurvey"]))
        self.assertFalse(calibration["ready_for_redispatch"])

    def test_07_invalid_coordinate_still_reported_after_reentry(self):
        """重新进入本次核对：无效坐标仍报出来。"""
        batch = self._batch()["entry"]
        self.svc.submit_check(
            batch_id=batch["id"], stake="12",
            data={"拍摄位置": "闸北", "拍摄坐标": "坐标待补", "定位照片": "PHOTO-12A"},
        )
        detail = self.svc.batch_detail(batch["id"])
        self.assertEqual([row["桩号"] for row in detail["invalid_coordinates"]], ["12"])
        calibration = self.svc.calibrate(1)
        self.assertEqual([row["桩号"] for row in calibration["invalid_coordinates"]], ["12"])
        self.assertIn("12", {row["桩号"] for row in calibration["missing_markers"]})

    def test_08_redispatch_blocked_then_records_receipts(self):
        """缺现场核对不能重新派发；补齐后下一班任务单记录依据回执。"""
        batch = self._batch()["entry"]
        self.svc.submit_check(
            batch_id=batch["id"], stake="11",
            data={"拍摄位置": "防浪墙", "拍摄坐标": "N32°39'02\" E117°19'11\"",
                  "定位照片": "PHOTO-11A"},
        )
        blocked = self.svc.redispatch(route_id=1)
        self.assertFalse(blocked["ok"])
        self.assertIn("12", {row["桩号"] for row in blocked["missing_markers"]})

        self.svc.submit_check(
            batch_id=batch["id"], stake="13",
            data={"拍摄位置": "背水坡", "拍摄坐标": "N32°39'35\" E117°19'58\"",
                  "定位照片": "PHOTO-13A"},
        )
        self.svc.request_route_change(stake="12", new_position="闸北", new_route_id=1)
        self.svc.submit_check(
            batch_id=batch["id"], stake="12",
            data={"拍摄位置": "闸北水闸", "拍摄坐标": "N32°39'18\" E117°19'40\"",
                  "定位照片": "PHOTO-12A"},
        )
        calibration = self.svc.calibrate(1)
        self.assertTrue(calibration["ready_for_redispatch"])
        self.assertEqual(calibration["missing_markers"], [])
        self.assertEqual({row["桩号"] for row in calibration["verified"]}, {"11", "12", "13"})

        result = self.svc.redispatch(route_id=1)
        self.assertTrue(result["ok"])
        task = result["entry"]
        self.assertEqual(task["依据回执"], "、".join(result["receipt_ids"]))
        self.assertEqual(set(result["receipt_ids"]),
                         {c["登记编号"] for c in store.get_route_checks(1)})
        self.assertEqual(self.svc.calibrate(1)["latest_dispatch"]["任务单"], task["登记编号"])
        receipts = {row["桩号"]: row for row in self.svc.route_receipts(1)}
        self.assertEqual(receipts["11"]["拍摄位置"], "防浪墙")
        self.assertEqual(receipts["12"]["拍摄位置"], "闸北水闸")
        self.assertEqual(receipts["13"]["定位照片"], "PHOTO-13A")

    def test_09_offline_interleaved_results_match_stakes(self):
        """先手机交 11、另一部设备发 12 换线，交错回传后逐条结果仍对得上桩号。"""
        batch = self._batch()["entry"]
        batch_ref = batch["批次编号"]
        first = self.sync.receive_offline_batch([
            {"_module": "marker_check", "_route_id": 1, "核对批次": batch_ref, "桩号": "11",
             "拍摄位置": "防浪墙", "拍摄坐标": "N32°39'02\" E117°19'11\"",
             "定位照片": "PHOTO-11A", "客户端回执号": "R-11-1"},
            {"_module": "marker_route_change", "_route_id": 1, "桩号": "12",
             "新位置": "闸北", "新路线版次": "v1.3", "申请时间": "2026-11-30 08:00:00",
             "负责人": "张巡护"},
        ])
        self.assertEqual(first["synced"], 2)
        self.assertEqual([item["module"] for item in first["items"]],
                         ["marker_check", "marker_route_change"])
        self.assertEqual(first["items"][0]["stake"], "11")
        self.assertEqual(first["items"][1]["stake"], "12")
        self.assertEqual(self._check(batch["id"], "11")["status"], "已确认")
        self.assertEqual(self._check(batch["id"], "12")["应交位置"], "闸北")

        # 复网重发同一条回执：不重复入库
        before = len(store.rows("marker_check"))
        second = self.sync.receive_offline_batch([
            {"_module": "marker_check", "_route_id": 1, "核对批次": batch_ref, "桩号": "11",
             "拍摄位置": "防浪墙", "拍摄坐标": "N32°39'02\" E117°19'11\"",
             "定位照片": "PHOTO-11A", "客户端回执号": "R-11-1"},
        ])
        self.assertEqual(second["synced"], 1)
        self.assertEqual(second["items"][0]["stake"], "11")
        self.assertEqual(second["items"][0]["id"], self._check(batch["id"], "11")["id"])
        self.assertEqual(len(store.rows("marker_check")), before)
        self.assertEqual(self._check(batch["id"], "11")["定位照片"], "PHOTO-11A")

    def test_10_client_batch_ref_is_idempotent(self):
        """同一个客户端批次号重复交办，返回原批次而不是再建一批。"""
        first = self.svc.create_batch(
            route_id=1, points=[{"桩号": "11"}], client_batch_ref="DEV-BATCH-1")
        second = self.svc.create_batch(
            route_id=1, points=[{"桩号": "11"}], client_batch_ref="DEV-BATCH-1")
        self.assertEqual(first["entry"]["id"], second["entry"]["id"])
        self.assertEqual(len(store.rows("marker_batch")), 1)
        self.assertEqual(len(store.rows("marker_check")), 1)

    def test_11_batch_rejects_duplicate_or_unknown_stakes(self):
        """同一批里桩号重复或找不到界桩时整批不落库。"""
        with self.assertRaises(Exception):
            self.svc.create_batch(route_id=1, points=[{"桩号": "11"}, {"桩号": "11"}])
        self.assertEqual(store.rows("marker_batch"), [])
        with self.assertRaises(Exception):
            self.svc.create_batch(route_id=1, points=[{"桩号": "99"}])
        self.assertEqual(store.rows("marker_batch"), [])

    def test_12_review_routes_registered_before_generic_module_route(self):
        """专用路由必须排在 `/api/{module}/{entry_id}` 之前，否则会被动态路径吃掉。"""
        from app.routers import ROUTERS, marker_review, resource
        from app.routers import resource as _resource

        self.assertIs(ROUTERS[0], marker_review)
        self.assertIs(ROUTERS[1], _resource)
        review_paths = {route.path for route in marker_review.router.routes}
        generic_paths = {route.path for route in resource.router.routes}
        self.assertIn("/api/marker-review/batches", review_paths)
        self.assertIn("/api/{module}/{entry_id}", generic_paths)
        self.assertNotIn("/api/marker-review/batches", generic_paths)
        self.assertIn("/api/marker-review/routes/{route_id}/redispatch", review_paths)

    def test_13_batch_detail_reports_pending_and_invalid(self):
        """重新进入本次核对：无效坐标与缺核对的桩分开报。"""
        batch = self._batch()["entry"]
        self.svc.submit_check(
            batch_id=batch["id"], stake="12",
            data={"拍摄位置": "西堤", "拍摄坐标": "N32°39'18\" E117°19'40\"",
                  "定位照片": "PHOTO-12A"},
        )
        self.svc.submit_check(
            batch_id=batch["id"], stake="13",
            data={"拍摄位置": "背水坡", "拍摄坐标": "N32°39'35\" E117°19'58\""},
        )
        detail = self.svc.batch_detail(batch["id"])
        self.assertEqual([row["桩号"] for row in detail["missing_stakes"]], ["13"])
        self.assertEqual(detail["invalid_coordinates"], [])
        self.assertEqual(detail["entry"]["核对进度"], "已确认 2/3")


if __name__ == "__main__":
    unittest.main()
