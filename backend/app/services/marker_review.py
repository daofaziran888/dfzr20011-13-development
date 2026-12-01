"""界桩批量核对领域服务。

堤上三根桩清理后要在一趟巡护里复查，片区界桩复设记录原先只能打开一条办一条。
本模块提供成组交办入口：一次交办多处点位，回执仍逐条对应桩号，并处理：

* 先到先核：11 的实拍先到，先确认，拍摄坐标与当时路线版次留档；
* 迟到更正：路线负责人的线路更正晚到，只影响未确认的桩（12 由西堤换到闸北），
  已确认回执保留原位置、原坐标和原版次；
* 缺照片留待补测：12 没拍到水闸定位照时保持「待补测」，不占用巡护凭据；
* 复网重发幂等：同一桩号回执再次到达，返回已确认的原条目而不是新增一条；
* 片区校核：按途经点核对回执算缺哪些桩，重新派发前可查，下一班任务单记录依据回执。
"""
from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# ── 状态常量 ──────────────────────────────────────────────
BATCH_PENDING = "待核对"
BATCH_CHECKING = "核对中"
BATCH_DONE = "已完成"
BATCH_WITHDRAWN = "已撤回"

CHECK_PENDING = "待核对"
CHECK_RETRY = "待补测"
CHECK_CONFIRMED = "已确认"
CHECK_RETURNED = "已退回"
CHECK_WITHDRAWN = "已撤回"

CHANGE_PENDING = "待生效"
CHANGE_APPLIED = "已生效"
CHANGE_REJECTED = "已拒绝"

REVIEW_MODULES = ("marker_batch", "marker_check", "marker_route_change")


class ReviewError(ValueError):
    """业务校验不通过；路由层转成 ok=False 的回执。"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def _code(prefix: str, number: int) -> str:
    return f"{prefix}-{number:04d}"


_DMS = re.compile(
    r"""^\s*(?P<lat_h>[NnSs])\s*(?P<lat_d>\d{1,3})\s*[°度]\s*
        (?P<lat_m>\d{1,2}(?:\.\d+)?)\s*['′分]?\s*
        (?:(?P<lat_s>\d{1,2}(?:\.\d+)?)\s*["″秒]?\s*)?
        [,，]?\s*
        (?P<lon_h>[EeWw])\s*(?P<lon_d>\d{1,3})\s*[°度]\s*
        (?P<lon_m>\d{1,2}(?:\.\d+)?)\s*['′分]?\s*
        (?:(?P<lon_s>\d{1,2}(?:\.\d+)?)\s*["″秒]?\s*)?$""",
    re.VERBOSE,
)

_DECIMAL = re.compile(
    r"^\s*(?P<lat>-?\d{1,3}(?:\.\d+)?)\s*[,，]\s*(?P<lon>-?\d{1,3}(?:\.\d+)?)\s*$"
)


def parse_coordinate(value: Any) -> tuple[float, float] | None:
    """解析经纬度；支持 `N32°38'12" E117°15'48"`、`32.6389,117.2633` 和 {经度,纬度}。

    返回 (纬度, 经度)；格式不合法或超出范围返回 None。
    """
    if value is None:
        return None
    if isinstance(value, dict):
        lat = value.get("lat", value.get("纬度"))
        lon = value.get("lon", value.get("经度", value.get("lng")))
        try:
            lat_f, lon_f = float(lat), float(lon)
        except (TypeError, ValueError):
            return None
        return (lat_f, lon_f) if -90 <= lat_f <= 90 and -180 <= lon_f <= 180 else None

    text = str(value).strip()
    if not text:
        return None

    decimal = _DECIMAL.match(text)
    if decimal:
        lat_f = float(decimal.group("lat"))
        lon_f = float(decimal.group("lon"))
        if -90 <= lat_f <= 90 and -180 <= lon_f <= 180:
            return lat_f, lon_f
        return None

    match = _DMS.match(text)
    if not match:
        return None

    def _dms(degrees: str, minutes: str, seconds: str | None) -> float | None:
        minute = float(minutes)
        second = float(seconds) if seconds else 0.0
        if minute >= 60 or second >= 60:
            return None
        return float(degrees) + minute / 60 + second / 3600

    lat = _dms(match.group("lat_d"), match.group("lat_m"), match.group("lat_s"))
    lon = _dms(match.group("lon_d"), match.group("lon_m"), match.group("lon_s"))
    if lat is None or lon is None:
        return None
    if match.group("lat_h").upper() == "S":
        lat = -lat
    if match.group("lon_h").upper() == "W":
        lon = -lon
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        import json

        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value).strip()


def _submission(data: dict[str, Any] | None) -> dict[str, str]:
    """把不同设备送来的字段名统一成核对项字段。"""
    data = data or {}
    result: dict[str, str] = {}
    mapping = {
        "拍摄位置": ("拍摄位置", "地点", "位置"),
        "拍摄坐标": ("拍摄坐标", "坐标", "经纬度", "gps"),
        "拍摄时间": ("拍摄时间", "拍摄日期"),
        "现场实测": ("现场实测", "实测", "实测记录"),
        "定位照片": ("定位照片", "照片", "照片编号", "photo"),
        "路线版次": ("路线版次", "版次", "route_version"),
        "备注说明": ("备注说明", "备注", "remark"),
        "操作人": ("操作人", "提交人", "负责人"),
    }
    for target, aliases in mapping.items():
        for alias in aliases:
            if alias in data and _text(data[alias]):
                result[target] = _text(data[alias])
                break
    if "拍摄坐标" not in result and (data.get("经度") or data.get("纬度")):
        result["拍摄坐标"] = f"{_text(data.get('纬度'))},{_text(data.get('经度'))}"
    if "定位照片" not in result:
        photos = data.get("照片编号") or data.get("定位照片编号")
        if _text(photos):
            result["定位照片"] = _text(photos)
    return result


def _unknown_stake_message(point: dict[str, Any], marker_rows: list[dict[str, Any]]) -> str:
    stake = _text(point.get("桩号"))
    hint = MarkerReviewService._suggest_marker_id(marker_rows, stake)
    if hint is not None:
        return f"桩号 {stake} 找不到对应界桩；界桩 {hint} 的桩号可能未登记，请先在界桩标识中补齐桩号"
    return f"桩号 {stake} 找不到对应界桩"


class MarkerBatchService(BaseModuleService):
    MODULE = "marker_batch"
    ENTITY = "核对批次"
    OPERATION_TERM = "交办核对"
    LIST_FIELDS = [
        "批次编号", "巡护路线", "路线版次", "桩号清单", "点位数量", "交办时间",
        "核对进度", "派发任务单", "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["批次编号", "巡护路线", "桩号清单"]
    STATUS_ORDER = [BATCH_PENDING, BATCH_CHECKING, BATCH_DONE, BATCH_WITHDRAWN]
    ACTION_RULES = {
        "交办核对": BATCH_PENDING,
        "完成核对": BATCH_DONE,
        "撤回记录": BATCH_WITHDRAWN,
    }
    NEGATIVE_ACTIONS = ["撤回记录"]


class MarkerCheckService(BaseModuleService):
    MODULE = "marker_check"
    ENTITY = "核对回执"
    OPERATION_TERM = "提交回执"
    LIST_FIELDS = [
        "桩号", "界桩编号", "核对批次", "拍摄位置", "拍摄坐标", "现场实测",
        "定位照片", "核对结果", "路线版次", "回执时间", "登记编号",
        "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["桩号", "界桩编号", "核对批次"]
    STATUS_ORDER = [CHECK_PENDING, CHECK_RETRY, CHECK_CONFIRMED, CHECK_RETURNED, CHECK_WITHDRAWN]
    ACTION_RULES = {
        "提交回执": CHECK_PENDING,
        "退回补测": CHECK_RETRY,
        "判定确认": CHECK_CONFIRMED,
        "撤回记录": CHECK_WITHDRAWN,
    }
    NEGATIVE_ACTIONS = ["退回补测", "撤回记录"]


class MarkerRouteChangeService(BaseModuleService):
    MODULE = "marker_route_change"
    ENTITY = "线路更正"
    OPERATION_TERM = "登记更正"
    LIST_FIELDS = [
        "桩号", "界桩编号", "原位置", "新位置", "原路线版次", "新路线版次",
        "申请时间", "收到时间", "变更状态", "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["桩号", "界桩编号", "新位置"]
    STATUS_ORDER = [CHANGE_PENDING, CHANGE_APPLIED, CHANGE_REJECTED]
    ACTION_RULES = {
        "生效更正": CHANGE_APPLIED,
        "登记更正": CHANGE_APPLIED,
        "拒绝更正": CHANGE_REJECTED,
    }
    NEGATIVE_ACTIONS = ["拒绝更正"]


class MarkerReviewService:
    """批量核对界桩的成组交办、逐条回执、片区校核与重新派发。"""

    # ── 批次与回执 ──────────────────────────────────────

    def create_batch(
        self,
        *,
        route_id: int,
        points: list[dict[str, Any]],
        operator: str = "",
        route_version: str | None = None,
        remark: str = "",
        client_batch_ref: str | None = None,
        dispatched_at: str | None = None,
    ) -> dict[str, Any]:
        """成组交办多处界桩点位，可同时带上各自的现拍实测数据。"""
        if not points:
            raise ReviewError("至少需要一个界桩点位")
        route = store.find("patrol_route", int(route_id))
        if route is None:
            raise ReviewError(f"巡护路线 {route_id} 不存在")

        if client_batch_ref:
            existing = next(
                (row for row in store.rows("marker_batch")
                 if row.get("客户端批次号") == client_batch_ref),
                None,
            )
            if existing is not None:
                return self.batch_detail(int(existing["id"]), message="该批次已交办，返回原批次")

        seen: set[str] = set()
        for point in points:
            stake = _text(point.get("桩号"))
            if not stake:
                raise ReviewError("点位缺少桩号")
            if stake in seen:
                raise ReviewError(f"桩号 {stake} 在本批中重复")
            seen.add(stake)

        now = dispatched_at or _now()
        version = route_version or _text(route.get("生效版本")) or "v1.0"

        with store.edit_many(["marker_batch", "marker_check", "marker", "patrol_route"]) as records:
            batch_rows = records["marker_batch"]
            check_rows = records["marker_check"]
            marker_rows = records["marker"]

            batch_id = _next_id(batch_rows)
            batch = {
                "id": batch_id,
                "status": BATCH_PENDING,
                "pending": True,
                "abnormal": False,
                "批次编号": _code("MBAT", batch_id),
                "巡护路线": _text(route.get("路线名称")),
                "路线id": int(route_id),
                "路线版次": version,
                "桩号清单": "、".join(sorted(seen, key=lambda s: (len(s), s))),
                "点位数量": len(points),
                "交办时间": now,
                "核对进度": "",
                "派发任务单": "",
                "派发回执": "",
                "客户端批次号": client_batch_ref or "",
                "登记编号": _code("MBAT", batch_id),
                "负责人": operator or _text(route.get("负责人")),
                "生效版本": "v1.0",
                "备注说明": remark or f"一趟巡护内复查 {len(points)} 处界桩",
            }
            batch_rows.append(batch)

            checks: list[dict[str, Any]] = []
            for point in points:
                marker = self._resolve_marker(marker_rows, point)
                if marker is None:
                    raise ReviewError(_unknown_stake_message(point, marker_rows))
                check_id = _next_id(check_rows)
                check = {
                    "id": check_id,
                    "status": CHECK_PENDING,
                    "pending": True,
                    "abnormal": False,
                    "桩号": _text(point.get("桩号")),
                    "界桩编号": _text(marker.get("界桩编号")),
                    "界桩id": int(marker["id"]),
                    "核对批次": batch["批次编号"],
                    "批次id": batch_id,
                    "拍摄位置": "",
                    "拍摄坐标": "",
                    "现场实测": "",
                    "定位照片": "",
                    "核对结果": "",
                    "坐标校验": "",
                    "位置校验": "",
                    "应交位置": _text(marker.get("设置位置")),
                    "路线版次": version,
                    "回执时间": "",
                    "客户端回执号": _text(point.get("客户端回执号")),
                    "登记编号": _code("MCHK", check_id),
                    "负责人": operator or _text(route.get("负责人")),
                    "生效版本": "v1.0",
                    "备注说明": "",
                }
                check_rows.append(check)
                checks.append(check)
                store.link_marker_check_to_marker(check_id, int(marker["id"]))
                # 一趟巡护覆盖这批点位：界桩作为本路线途经点
                store.link_marker_to_route(int(marker["id"]), int(route_id))

                submitted = _submission(point)
                if submitted:
                    self._apply_submission(check, submitted, marker)
                    if check["status"] == CHECK_CONFIRMED:
                        # 随交办一起到的现拍实测，确认后同样计入这趟巡护凭据
                        store.link_marker_check_to_route(check_id, int(route_id))

            self._refresh_batch(batch, checks)
            store.link_batch_check_to_route(batch_id, int(route_id))
            for check in checks:
                store.link_ref("marker_batch", batch_id, "marker_check", int(check["id"]), "batch_checks")

        return {
            "ok": True,
            "message": f"已交办 {len(points)} 处界桩核对",
            "entry": batch,
            "items": checks,
        }

    def submit_check(
        self,
        *,
        batch_id: int | None = None,
        check_id: int | None = None,
        stake: str | None = None,
        route_id: int | None = None,
        data: dict[str, Any] | None = None,
        client_ref: str | None = None,
    ) -> dict[str, Any]:
        """提交一条回执；已确认的桩号再次到达时返回原条目，不覆盖留档。"""
        payload = _submission(data)
        if client_ref:
            payload["客户端回执号"] = _text(client_ref)

        with store.edit_many(["marker_batch", "marker_check", "marker", "patrol_route"]) as records:
            check_rows = records["marker_check"]
            batch_rows = records["marker_batch"]
            marker_rows = records["marker"]

            check = self._locate_check(
                check_rows, batch_id=batch_id, check_id=check_id,
                stake=stake, route_id=route_id,
            )
            batch = next((row for row in batch_rows if row["id"] == check.get("批次id")), None)
            if batch is None:
                raise ReviewError(f"核对批次 {check.get('批次id')} 不存在")
            if batch.get("status") == BATCH_WITHDRAWN:
                raise ReviewError("核对批次已撤回，不能提交回执")

            if payload.get("客户端回执号") and not check.get("客户端回执号"):
                duplicate = next(
                    (row for row in check_rows
                     if row.get("客户端回执号") == payload["客户端回执号"]
                     and row["id"] != check["id"]),
                    None,
                )
                if duplicate is not None:
                    return self._result_for(duplicate, batch, created=False,
                                            message="该回执已入库，返回原条目")

            if check.get("status") == CHECK_CONFIRMED:
                # 复网重发：保留拍摄坐标和当时路线版次，返回原条目
                return self._result_for(
                    check, batch, created=False,
                    message=f"第 {check.get('桩号')} 桩已在{check.get('拍摄位置') or '现场'}确认，返回原回执",
                )

            marker = next((row for row in marker_rows if row["id"] == check.get("界桩id")), None)
            self._apply_submission(check, payload, marker)
            self._refresh_batch(batch, [row for row in check_rows if row.get("批次id") == batch["id"]])

            confirmed = check["status"] == CHECK_CONFIRMED
            if confirmed:
                store.link_marker_check_to_route(int(check["id"]), int(batch.get("路线id", 0)))
            message = (
                f"第 {check['桩号']} 桩已确认"
                if confirmed
                else f"第 {check['桩号']} 桩{check['核对结果']}，留待补测"
            )
            return self._result_for(check, batch, created=True, message=message)

    def _locate_check(
        self,
        check_rows: list[dict[str, Any]],
        *,
        batch_id: int | None,
        check_id: int | None,
        stake: str | None,
        route_id: int | None,
    ) -> dict[str, Any]:
        if check_id is not None:
            check = next((row for row in check_rows if row["id"] == int(check_id)), None)
            if check is None:
                raise ReviewError(f"核对回执 {check_id} 不存在")
            if batch_id is not None and check.get("批次id") != int(batch_id):
                raise ReviewError("回执不属于该核对批次")
            return check

        stake_text = _text(stake)
        if not stake_text:
            raise ReviewError("缺少桩号")

        if batch_id is not None:
            candidates = [
                row for row in check_rows
                if row.get("批次id") == int(batch_id) and _text(row.get("桩号")) == stake_text
            ]
            if not candidates:
                raise ReviewError(f"批次 {batch_id} 中没有桩号 {stake_text}")
            return self._prefer_existing(candidates)

        # 不带批次：找该路线最近一次未撤回的批次
        batch_candidates = [
            row for row in store.rows("marker_batch")
            if row.get("status") != BATCH_WITHDRAWN
            and (route_id is None or row.get("路线id") == int(route_id))
        ]
        batch_candidates.sort(key=lambda row: int(row.get("id", 0)), reverse=True)
        for batch in batch_candidates:
            candidates = [
                row for row in check_rows
                if row.get("批次id") == batch["id"] and _text(row.get("桩号")) == stake_text
            ]
            if candidates:
                return self._prefer_existing(candidates)
        raise ReviewError(f"没有找到桩号 {stake_text} 的核对项")

    @staticmethod
    def _prefer_existing(candidates: list[dict[str, Any]]) -> dict[str, Any]:
        confirmed = [row for row in candidates if row.get("status") == CHECK_CONFIRMED]
        pool = confirmed or candidates
        return sorted(pool, key=lambda row: int(row.get("id", 0)))[0]

    # ── 迟到的线路更正 ──────────────────────────────────

    def request_route_change(
        self,
        *,
        marker_id: int | None = None,
        stake: str | None = None,
        new_position: str | None = None,
        new_route_id: int | None = None,
        route_version: str | None = None,
        requested_at: str | None = None,
        operator: str = "",
        reason: str = "",
        batch_id: int | None = None,
    ) -> dict[str, Any]:
        """登记路线负责人的线路更正；已确认回执保留原位置、原坐标与原版次。"""
        with store.edit_many(
            ["marker_route_change", "marker_check", "marker_batch", "marker", "patrol_route"]
        ) as records:
            marker_rows = records["marker"]
            marker = self._resolve_marker(marker_rows, {"界桩id": marker_id, "桩号": stake})
            if marker is None:
                raise ReviewError(f"找不到界桩 {marker_id or stake}")
            marker_id = int(marker["id"])
            stake_text = _text(stake) or str(marker_id)

            new_position = _text(new_position)
            if not new_position:
                raise ReviewError("缺少更正后的位置")

            batch = self._target_batch(records["marker_batch"], batch_id=batch_id, route_id=new_route_id)
            old_position = _text(marker.get("设置位置"))
            old_version = _text(batch.get("路线版次")) if batch else ""
            received_at = _now()
            late = bool(requested_at) and bool(batch) and requested_at < _text(batch.get("交办时间"))

            change_rows = records["marker_route_change"]
            change_id = _next_id(change_rows)
            change = {
                "id": change_id,
                "status": CHANGE_APPLIED,
                "pending": False,
                "abnormal": late,
                "桩号": stake_text,
                "界桩编号": _text(marker.get("界桩编号")),
                "界桩id": marker_id,
                "原位置": old_position,
                "新位置": new_position,
                "原路线版次": old_version,
                "新路线版次": route_version or (batch or {}).get("路线版次", old_version),
                "申请时间": requested_at or received_at,
                "收到时间": received_at,
                "变更状态": CHANGE_APPLIED,
                "迟到": late,
                "路线id": int(new_route_id) if new_route_id else (batch or {}).get("路线id"),
                "影响": "",
                "登记编号": _code("MRCH", change_id),
                "负责人": operator or _text(marker.get("负责人")),
                "生效版本": "v1.0",
                "备注说明": reason or f"线路更正：{old_position or '未登记'}→{new_position}",
            }
            change_rows.append(change)

            # 界桩本身改为新位置；旧路线途经点关系随更正迁移
            marker["设置位置"] = new_position
            if new_route_id:
                for row in store.get_refs_from("marker", marker_id, "waypoint_on"):
                    if row["target_id"] != int(new_route_id):
                        store.unlink_marker_from_route(marker_id, row["target_id"])
                store.link_marker_to_route(marker_id, int(new_route_id))

            affected = self._apply_change_to_checks(
                records["marker_check"], records["marker_batch"],
                marker_id=marker_id, stake=stake_text, new_position=new_position,
                route_version=change["新路线版次"], batch_id=batch_id,
            )
            if affected:
                change["影响"] = (
                    "待补测回执已改按新位置核对；已确认回执保留原位置与原版次"
                    if any(row.get("status") != CHECK_CONFIRMED for row in affected)
                    else "全部回执已确认，保留原位置与原版次"
                )
            else:
                change["影响"] = "该桩尚无核对项，仅登记位置更正"

            for row in records["marker_batch"]:
                if row.get("id") == (batch or {}).get("id"):
                    self._refresh_batch(
                        row,
                        [check for check in records["marker_check"] if check.get("批次id") == row["id"]],
                    )

            return {
                "ok": True,
                "message": f"第 {stake_text} 桩线路已更正为{new_position}" + ("（更正迟到）" if late else ""),
                "entry": change,
                "affected_checks": affected,
            }

    def _apply_change_to_checks(
        self,
        check_rows: list[dict[str, Any]],
        batch_rows: list[dict[str, Any]],
        *,
        marker_id: int,
        stake: str,
        new_position: str,
        route_version: str,
        batch_id: int | None,
    ) -> list[dict[str, Any]]:
        affected: list[dict[str, Any]] = []
        open_batches = {
            row["id"] for row in batch_rows
            if row.get("status") not in (BATCH_DONE, BATCH_WITHDRAWN) and not row.get("派发任务单")
        }
        for row in check_rows:
            if row.get("界桩id") != marker_id and _text(row.get("桩号")) != stake:
                continue
            if row.get("批次id") not in open_batches:
                continue
            if batch_id is not None and row.get("批次id") != int(batch_id):
                continue
            # 已确认回执是当时现场的凭据，不因迟到的更正改写
            if row.get("status") == CHECK_CONFIRMED:
                affected.append(row)
                continue
            row["应交位置"] = new_position
            row["路线版次"] = route_version or row.get("路线版次", "")
            row["位置校验"] = "路线已更正"
            if not row.get("核对结果"):
                row["核对结果"] = f"路线更正为{new_position}，待现场核对"
            affected.append(row)
        return affected

    # ── 片区校核与重新派发 ──────────────────────────────

    def calibrate(self, route_id: int) -> dict[str, Any]:
        """按途经点核对回执办理片区校核：缺哪些桩、哪些坐标无效、依据哪些回执。"""
        route = store.find("patrol_route", int(route_id))
        if route is None:
            raise ReviewError(f"巡护路线 {route_id} 不存在")

        waypoints = store.get_route_waypoints(int(route_id))
        batches = [
            row for row in store.rows("marker_batch")
            if row.get("路线id") == int(route_id) and row.get("status") != BATCH_WITHDRAWN
        ]
        batches.sort(key=lambda row: int(row.get("id", 0)), reverse=True)
        batch = batches[0] if batches else None
        checks = store.get_batch_checks(int(batch["id"])) if batch else []
        if not checks:
            checks = store.get_route_checks(int(route_id))

        verified: list[dict[str, Any]] = []
        missing: list[dict[str, Any]] = []
        invalid: list[dict[str, Any]] = []
        retry: list[dict[str, Any]] = []

        checks_by_marker = {int(row.get("界桩id", 0)): row for row in checks}
        for marker in waypoints:
            marker_id = int(marker["id"])
            check = checks_by_marker.get(marker_id)
            if check is None:
                # 桩号对得上也算（老数据可能没有界桩id）
                check = next(
                    (row for row in checks if _text(row.get("界桩编号")) == _text(marker.get("界桩编号"))),
                    None,
                )
            if check is not None and check.get("status") == CHECK_CONFIRMED:
                verified.append(self._receipt_view(check))
                continue
            reason = "尚无现场核对回执"
            if check is not None:
                reason = check.get("核对结果") or "尚未确认"
                if check.get("status") == CHECK_RETRY:
                    retry.append(self._receipt_view(check))
                if check.get("坐标校验") == "无效":
                    invalid.append({
                        "桩号": check.get("桩号"),
                        "界桩编号": check.get("界桩编号"),
                        "拍摄坐标": check.get("拍摄坐标"),
                        "原因": check.get("核对结果") or "坐标无效",
                    })
            missing.append({
                "桩号": _text(marker.get("桩号")) or (check or {}).get("桩号", ""),
                "界桩id": marker_id,
                "界桩编号": marker.get("界桩编号"),
                "设置位置": marker.get("设置位置"),
                "缺项": reason,
            })

        for check in checks:
            if check.get("坐标校验") == "无效" and not any(
                row["桩号"] == check.get("桩号") and row["拍摄坐标"] == check.get("拍摄坐标")
                for row in invalid
            ):
                invalid.append({
                    "桩号": check.get("桩号"),
                    "界桩编号": check.get("界桩编号"),
                    "拍摄坐标": check.get("拍摄坐标"),
                    "原因": check.get("核对结果") or "坐标无效",
                })

        latest_dispatch = self._latest_dispatch(int(route_id))
        return {
            "route": route,
            "batch": batch,
            "waypoints": waypoints,
            "receipts": [self._receipt_view(row) for row in checks],
            "verified": verified,
            "missing_markers": missing,
            "pending_resurvey": retry,
            "invalid_coordinates": invalid,
            "ready_for_redispatch": bool(verified) and not missing,
            "receipt_ids": [row["回执编号"] for row in verified],
            "latest_dispatch": latest_dispatch,
        }

    def redispatch(self, *, batch_id: int | None = None, route_id: int | None = None,
                   operator: str = "") -> dict[str, Any]:
        """片区校核通过后派发下一班；任务单记录本班依据的核对回执。"""
        if batch_id is not None:
            batch = next((row for row in store.rows("marker_batch") if row["id"] == int(batch_id)), None)
            if batch is None:
                raise ReviewError(f"核对批次 {batch_id} 不存在")
            route_id = int(batch.get("路线id", 0))
        elif route_id is None:
            raise ReviewError("缺少核对批次或巡护路线")
        route_id = int(route_id)

        calibration = self.calibrate(route_id)
        if calibration["missing_markers"]:
            names = "、".join(str(row.get("桩号") or row.get("界桩编号")) for row in calibration["missing_markers"])
            return {
                "ok": False,
                "message": f"仍有界桩缺现场核对：{names}，已留待补测",
                "missing_markers": calibration["missing_markers"],
                "invalid_coordinates": calibration["invalid_coordinates"],
                "entry": None,
            }
        if not calibration["verified"]:
            return {
                "ok": False,
                "message": "本路线还没有可用的途经点核对回执",
                "missing_markers": calibration["missing_markers"],
                "entry": None,
            }

        receipt_ids = calibration["receipt_ids"]
        route = calibration["route"]
        target_batch = calibration["batch"]

        with store.edit_many(["dispatch", "marker_batch", "patrol_route"]) as records:
            dispatch_rows = records["dispatch"]
            task = store._next_dispatch(route)
            if task is None:
                raise ReviewError(f"巡护路线 {route_id} 不存在")
            new_id = _next_id(dispatch_rows)
            task["id"] = new_id
            task["登记编号"] = _code("DISP", new_id)
            task["任务内容"] = f"巡护任务：{route.get('路线名称', '')}（界桩复核后片区校核）"
            task["完成状态"] = "待执行"
            task["负责人"] = operator or _text(route.get("负责人"))
            task["依据回执"] = "、".join(receipt_ids)
            task["核对批次"] = (target_batch or {}).get("批次编号", "")
            task["备注说明"] = (
                f"依据界桩核对回执 {'、'.join(receipt_ids)} 派发；"
                f"覆盖 {len(calibration['waypoints'])} 处途经点"
            )
            dispatch_rows.append(task)
            store.link_ref("patrol_route", route_id, "dispatch", new_id, "auto_generate")
            store.link_ref("patrol_route", route_id, "dispatch", new_id, "redispatch_after_check")

            if target_batch:
                batch_rows = records["marker_batch"]
                batch_row = next((row for row in batch_rows if row["id"] == target_batch["id"]), None)
                if batch_row is not None:
                    batch_row["派发任务单"] = task["登记编号"]
                    batch_row["派发回执"] = "、".join(receipt_ids)
                    batch_row["status"] = BATCH_DONE
                    batch_row["pending"] = False
                    batch_row["备注说明"] = (
                        f"{batch_row.get('备注说明', '')}；已凭核对回执派发 {task['登记编号']}"
                    ).strip("；")

        return {
            "ok": True,
            "message": f"已派发下一班 {task['登记编号']}，依据回执 {'、'.join(receipt_ids)}",
            "entry": task,
            "receipt_ids": receipt_ids,
            "route_id": route_id,
        }

    # ── 查询 ────────────────────────────────────────────

    def batch_detail(self, batch_id: int, message: str | None = None) -> dict[str, Any]:
        batch = next((row for row in store.rows("marker_batch") if row["id"] == int(batch_id)), None)
        if batch is None:
            raise ReviewError(f"核对批次 {batch_id} 不存在")
        checks = store.get_batch_checks(int(batch_id))
        invalid = [
            {
                "桩号": row.get("桩号"),
                "界桩编号": row.get("界桩编号"),
                "拍摄坐标": row.get("拍摄坐标"),
                "原因": row.get("核对结果") or "坐标无效",
            }
            for row in checks
            if row.get("坐标校验") == "无效"
        ]
        batch["核对进度"] = self._progress(checks)
        return {
            "ok": True,
            "message": message or "核对批次详情",
            "entry": batch,
            "items": checks,
            "invalid_coordinates": invalid,
            "missing_stakes": [
                {
                    "桩号": row.get("桩号"),
                    "界桩编号": row.get("界桩编号"),
                    "缺项": row.get("核对结果") or "尚未确认",
                }
                for row in checks
                if row.get("status") != CHECK_CONFIRMED
            ],
        }

    def list_batches(self, *, status: str | None = None, route_id: int | None = None,
                     keyword: str | None = None, page: int = 1, size: int = 20) -> tuple[list[dict[str, Any]], int]:
        rows = list(store.rows("marker_batch"))
        if status:
            rows = [row for row in rows if row.get("status") == status]
        if route_id is not None:
            rows = [row for row in rows if row.get("路线id") == int(route_id)]
        if keyword:
            needle = keyword.casefold()
            rows = [
                row for row in rows
                if needle in _text(row.get("批次编号")).casefold()
                or needle in _text(row.get("桩号清单")).casefold()
                or needle in _text(row.get("巡护路线")).casefold()
            ]
        rows.sort(key=lambda row: int(row.get("id", 0)), reverse=True)
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def route_receipts(self, route_id: int) -> list[dict[str, Any]]:
        """这趟巡护的凭据：逐条对应桩号，已确认的回执才算数。"""
        rows = store.get_route_checks(int(route_id))
        if not rows:
            # 兼容：未显式登记凭据、但批次已交办到该路线的历史数据
            rows = [
                check for batch in store.rows("marker_batch")
                if batch.get("路线id") == int(route_id)
                for check in store.get_batch_checks(int(batch["id"]))
            ]
        return [self._receipt_view(row) for row in rows if row.get("status") == CHECK_CONFIRMED]

    def route_dispatches(self, route_id: int) -> list[dict[str, Any]]:
        refs = store.get_refs_from("patrol_route", int(route_id), "redispatch_after_check")
        dispatches = [store.find("dispatch", row["target_id"]) for row in refs]
        return [row for row in dispatches if row]

    # ── 离线回传 ────────────────────────────────────────

    def handle_offline_item(self, item: dict[str, Any]) -> dict[str, Any]:
        """离线队列回传：同一桩号重复到达时按幂等处理。"""
        module = _text(item.get("_module"))
        values = {key: value for key, value in item.items() if not key.startswith("_")}
        try:
            if module == "marker_batch":
                points = values.get("点位")
                if isinstance(points, str):
                    # 离线队列把多点位压成一段 JSON 字符串随队暂存
                    try:
                        import json

                        points = json.loads(points)
                    except (TypeError, ValueError):
                        points = None
                if not isinstance(points, list):
                    points = [values]
                result = self.create_batch(
                    route_id=int(item.get("_route_id") or values.get("路线id") or 0),
                    points=points,
                    operator=_text(values.get("负责人") or values.get("操作人")),
                    route_version=_text(values.get("路线版次")) or None,
                    remark=_text(values.get("备注说明")),
                    client_batch_ref=_text(values.get("客户端批次号")) or None,
                    dispatched_at=_text(values.get("交办时间")) or None,
                )
            elif module == "marker_check":
                batch_ref = values.get("批次id")
                if not _text(batch_ref):
                    code = _text(values.get("核对批次") or values.get("批次编号"))
                    if code:
                        batch_ref = next(
                            (row["id"] for row in store.rows("marker_batch")
                             if row.get("批次编号") == code),
                            None,
                        )
                result = self.submit_check(
                    batch_id=int(batch_ref) if _text(batch_ref) else None,
                    stake=_text(values.get("桩号")) or None,
                    route_id=int(item.get("_route_id")) if item.get("_route_id") else None,
                    data=values,
                    client_ref=_text(values.get("客户端回执号")) or None,
                )
            elif module == "marker_route_change":
                result = self.request_route_change(
                    marker_id=int(values["界桩id"]) if _text(values.get("界桩id")) else None,
                    stake=_text(values.get("桩号")) or None,
                    new_position=_text(values.get("新位置")),
                    new_route_id=int(item.get("_route_id")) if item.get("_route_id") else None,
                    route_version=_text(values.get("新路线版次")) or None,
                    requested_at=_text(values.get("申请时间")) or None,
                    operator=_text(values.get("负责人") or values.get("操作人")),
                    reason=_text(values.get("备注说明")),
                    batch_id=int(values["批次id"]) if _text(values.get("批次id")) else None,
                )
            else:
                raise ReviewError(f"未知的核对模块 {module}")
        except ReviewError as error:
            return {"ok": False, "module": module, "message": str(error), "entry": None}

        entry = result.get("entry") or {}
        return {
            "ok": True,
            "module": module,
            "action": module,
            "id": entry.get("id"),
            "stake": entry.get("桩号"),
            "status": entry.get("status"),
            "message": result.get("message", ""),
            "entry": entry,
        }

    # ── 内部工具 ────────────────────────────────────────

    def _resolve_marker(self, marker_rows: list[dict[str, Any]], point: dict[str, Any]) -> dict[str, Any] | None:
        marker_id = point.get("界桩id") or point.get("marker_id")
        if _text(marker_id):
            try:
                found = next((row for row in marker_rows if row["id"] == int(marker_id)), None)
            except (TypeError, ValueError):
                found = None
            if found is not None:
                return found
        number = _text(point.get("界桩编号"))
        if number:
            found = next((row for row in marker_rows if _text(row.get("界桩编号")) == number), None)
            if found is not None:
                return found
        stake = _text(point.get("桩号"))
        if not stake:
            return None
        # 先用界桩自己登记的桩号匹配
        found = next(
            (row for row in marker_rows if _text(row.get("桩号")) == stake),
            None,
        )
        if found is not None:
            return found
        if stake.isdigit():
            found = next((row for row in marker_rows if row["id"] == int(stake)), None)
            if found is not None:
                return found
            suffix = f"-{int(stake):03d}"
            found = next(
                (row for row in marker_rows if _text(row.get("界桩编号")).endswith(suffix)),
                None,
            )
            if found is not None:
                return found
        return next((row for row in marker_rows if _text(row.get("界桩编号")) == stake), None)

    @staticmethod
    def _suggest_marker_id(marker_rows: list[dict[str, Any]], stake: str) -> int | None:
        """找不到桩号时，照界桩编号末位数字猜一个最接近的，方便排查。"""
        if not stake.isdigit():
            return None
        for row in marker_rows:
            number = _text(row.get("界桩编号"))
            if number.endswith(f"-{int(stake):03d}"):
                return int(row["id"])
        return None

    def _apply_submission(
        self,
        check: dict[str, Any],
        payload: dict[str, str],
        marker: dict[str, Any] | None,
    ) -> None:
        """把一条现拍实测写进核对项，并给出核对结果。"""
        for field in ("拍摄位置", "拍摄坐标", "现场实测", "定位照片"):
            if payload.get(field):
                check[field] = payload[field]
        if payload.get("拍摄时间"):
            check["拍摄时间"] = payload["拍摄时间"]
        if payload.get("路线版次"):
            check["路线版次"] = payload["路线版次"]
        if payload.get("操作人"):
            check["负责人"] = payload["操作人"]
        if payload.get("备注说明"):
            check["备注说明"] = payload["备注说明"]
        if payload.get("客户端回执号"):
            check["客户端回执号"] = payload["客户端回执号"]

        check["回执时间"] = _now()
        coordinate = _text(check.get("拍摄坐标"))
        marker = marker or {}
        expected = _text(check.get("应交位置")) or _text(marker.get("设置位置"))

        if not coordinate:
            check["坐标校验"] = "无效"
            check["核对结果"] = "缺少拍摄坐标"
            check["status"] = CHECK_RETRY
            check["pending"] = True
            check["abnormal"] = True
            return
        if parse_coordinate(coordinate) is None:
            check["坐标校验"] = "无效"
            check["核对结果"] = "坐标无效"
            check["status"] = CHECK_RETRY
            check["pending"] = True
            check["abnormal"] = True
            return
        check["坐标校验"] = "有效"

        if not _text(check.get("定位照片")):
            check["核对结果"] = "缺少定位照片"
            check["status"] = CHECK_RETRY
            check["pending"] = True
            check["abnormal"] = False
            return

        shot_at = _text(check.get("拍摄位置"))
        if expected and shot_at and not self._position_matches(expected, shot_at):
            check["位置校验"] = "不符"
            check["核对结果"] = f"拍摄位置与应交位置{expected}不符"
            check["status"] = CHECK_RETRY
            check["pending"] = True
            check["abnormal"] = True
            return

        check["位置校验"] = "相符"
        check["核对结果"] = "已确认"
        check["status"] = CHECK_CONFIRMED
        check["pending"] = False
        check["abnormal"] = False

    @staticmethod
    def _position_matches(expected: str, shot_at: str) -> bool:
        """拍摄位置可以写成更完整的地名（闸北水闸 / 闸北），互相包含即算相符。"""
        expected = expected.strip()
        shot_at = shot_at.strip()
        return expected in shot_at or shot_at in expected

    def _refresh_batch(self, batch: dict[str, Any], checks: list[dict[str, Any]]) -> None:
        batch["核对进度"] = self._progress(checks)
        confirmed = sum(1 for row in checks if row.get("status") == CHECK_CONFIRMED)
        retry = sum(1 for row in checks if row.get("status") == CHECK_RETRY)
        batch["abnormal"] = any(row.get("abnormal") for row in checks)
        if checks and confirmed == len(checks):
            batch["status"] = BATCH_DONE
            batch["pending"] = False
        elif confirmed or retry or any(row.get("核对结果") for row in checks):
            batch["status"] = BATCH_CHECKING
            batch["pending"] = True
        else:
            batch["status"] = BATCH_PENDING
            batch["pending"] = True

    @staticmethod
    def _progress(checks: list[dict[str, Any]]) -> str:
        confirmed = sum(1 for row in checks if row.get("status") == CHECK_CONFIRMED)
        return f"已确认 {confirmed}/{len(checks)}"

    @staticmethod
    def _receipt_view(check: dict[str, Any]) -> dict[str, Any]:
        return {
            "回执编号": check.get("登记编号"),
            "桩号": check.get("桩号"),
            "界桩编号": check.get("界桩编号"),
            "拍摄位置": check.get("拍摄位置"),
            "拍摄坐标": check.get("拍摄坐标"),
            "定位照片": check.get("定位照片"),
            "核对结果": check.get("核对结果"),
            "路线版次": check.get("路线版次"),
            "回执时间": check.get("回执时间"),
            "状态": check.get("status"),
        }

    @staticmethod
    def _result_for(check: dict[str, Any], batch: dict[str, Any], *, created: bool, message: str) -> dict[str, Any]:
        return {
            "ok": True,
            "created": created,
            "message": message,
            "entry": check,
            "batch": batch,
        }

    def _target_batch(self, batch_rows: list[dict[str, Any]], *, batch_id: int | None,
                      route_id: int | None) -> dict[str, Any] | None:
        if batch_id is not None:
            return next((row for row in batch_rows if row["id"] == int(batch_id)), None)
        candidates = [row for row in batch_rows if row.get("status") not in (BATCH_DONE, BATCH_WITHDRAWN)]
        if route_id is not None:
            candidates = [row for row in candidates if row.get("路线id") == int(route_id)]
        candidates.sort(key=lambda row: int(row.get("id", 0)), reverse=True)
        return candidates[0] if candidates else None

    @staticmethod
    def _latest_dispatch(route_id: int) -> dict[str, Any] | None:
        refs = store.get_refs_from("patrol_route", int(route_id), "redispatch_after_check")
        rows = [store.find("dispatch", row["target_id"]) for row in refs]
        rows = [row for row in rows if row]
        if not rows:
            return None
        row = sorted(rows, key=lambda item: int(item.get("id", 0)))[-1]
        return {
            "任务单": row.get("登记编号"),
            "任务内容": row.get("任务内容"),
            "依据回执": row.get("依据回执", ""),
            "核对批次": row.get("核对批次", ""),
            "执行时段": row.get("执行时段"),
        }
