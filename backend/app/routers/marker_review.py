"""批量核对界桩接口：成组交办、逐条回执、迟到线路更正、片区校核与重新派发。

注意：本路由含两段路径（如 `/api/marker-review/batches`），必须注册在通用资源路由
`/api/{module}/{entry_id}` 之前，否则会被动态路径抢先匹配而返回 422。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query

from app.schemas import ActionResult
from app.services.marker_review import MarkerReviewService, ReviewError
from app.store import store

router = APIRouter(prefix="/api/marker-review", tags=["批量核对界桩"])

service = MarkerReviewService()


@router.get("/batches")
def list_batches(
    status: str | None = Query(default=None),
    route_id: int | None = Query(default=None),
    keyword: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    """成组交办的核对批次列表，按交办时间倒序。"""
    items, total = service.list_batches(
        status=status, route_id=route_id, keyword=keyword, page=page, size=size)
    return {"items": items, "total": total, "page": page, "size": size}


@router.post("/batches")
def create_batch(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """一次交办多处界桩点位，可同时带上各自的现拍实测数据。"""
    body = payload.get("values", payload)
    try:
        return service.create_batch(
            route_id=int(body.get("route_id") or body.get("路线id") or 0),
            points=body.get("points") or body.get("点位") or [],
            operator=str(body.get("operator") or body.get("负责人") or ""),
            route_version=body.get("route_version") or body.get("路线版次"),
            remark=str(body.get("remark") or body.get("备注说明") or ""),
            client_batch_ref=body.get("client_batch_ref") or body.get("客户端批次号"),
        )
    except ReviewError as error:
        return {"ok": False, "message": str(error), "entry": None, "items": []}


@router.get("/batches/{batch_id}")
def batch_detail(batch_id: int) -> dict[str, Any]:
    """重新进入本次核对：看缺哪些桩、哪个坐标仍无效。"""
    try:
        return service.batch_detail(batch_id)
    except ReviewError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.post("/batches/{batch_id}/checks")
def submit_check(batch_id: int, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """按桩号提交回执；已确认的桩号再次到达时返回原条目。"""
    body = payload.get("values", payload)
    try:
        return service.submit_check(
            batch_id=batch_id,
            stake=str(body.get("stake") or body.get("桩号") or "") or None,
            check_id=int(body["check_id"]) if body.get("check_id") else None,
            data=body,
            client_ref=body.get("client_ref") or body.get("客户端回执号"),
        )
    except ReviewError as error:
        return {"ok": False, "message": str(error), "entry": None}


@router.post("/checks/{check_id}")
def submit_check_by_id(check_id: int, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """按回执编号补交或重发回执。"""
    body = payload.get("values", payload)
    try:
        return service.submit_check(
            check_id=check_id,
            data=body,
            client_ref=body.get("client_ref") or body.get("客户端回执号"),
        )
    except ReviewError as error:
        return {"ok": False, "message": str(error), "entry": None}


@router.post("/route-changes")
def request_route_change(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """路线负责人的线路更正（可能迟到）。"""
    body = payload.get("values", payload)
    try:
        return service.request_route_change(
            marker_id=int(body["marker_id"]) if body.get("marker_id") else None,
            stake=str(body.get("stake") or body.get("桩号") or "") or None,
            new_position=body.get("new_position") or body.get("新位置"),
            new_route_id=int(body["route_id"]) if body.get("route_id") else None,
            route_version=body.get("route_version") or body.get("新路线版次"),
            requested_at=body.get("requested_at") or body.get("申请时间"),
            operator=str(body.get("operator") or body.get("负责人") or ""),
            reason=str(body.get("reason") or body.get("备注说明") or ""),
            batch_id=int(body["batch_id"]) if body.get("batch_id") else None,
        )
    except ReviewError as error:
        return {"ok": False, "message": str(error), "entry": None, "affected_checks": []}


@router.get("/routes/{route_id}/calibration")
def route_calibration(route_id: int) -> dict[str, Any]:
    """巡护路线凭途经点核对回执办理片区校核。"""
    try:
        return service.calibrate(route_id)
    except ReviewError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.post("/routes/{route_id}/redispatch")
def redispatch(route_id: int, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """片区校核后派发下一班；任务单记录依据回执。"""
    body = payload.get("values", payload) or {}
    try:
        return service.redispatch(
            batch_id=int(body["batch_id"]) if body.get("batch_id") else None,
            route_id=route_id,
            operator=str(body.get("operator") or body.get("负责人") or ""),
        )
    except ReviewError as error:
        return {"ok": False, "message": str(error), "entry": None}


@router.get("/routes/{route_id}/receipts")
def route_receipts(route_id: int) -> list[dict[str, Any]]:
    """这趟巡护的凭据：逐条对应桩号的核对回执。"""
    return service.route_receipts(route_id)


@router.get("/routes/{route_id}/dispatches")
def route_dispatches(route_id: int) -> list[dict[str, Any]]:
    """重新派发后，路线下一班用了哪份回执。"""
    return service.route_dispatches(route_id)


@router.get("/markers/{marker_id}/receipts")
def marker_receipts(marker_id: int) -> list[dict[str, Any]]:
    """复网后按桩回查：该桩的全部核对回执，最新在前。"""
    if store.find("marker", marker_id) is None:
        raise HTTPException(status_code=404, detail=f"界桩 {marker_id} 不存在")
    return [service._receipt_view(row) for row in store.get_marker_checks(marker_id)]
