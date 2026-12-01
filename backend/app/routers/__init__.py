"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。

批量核对界桩的专用路由必须排在通用资源路由之前：通用路由有 `/api/{module}/{entry_id}`，
排在后面会把 `/api/marker-review/...` 当成模块名吃掉。"""
from __future__ import annotations

from app.routers import marker_review, resource

ROUTERS = [marker_review, resource]
