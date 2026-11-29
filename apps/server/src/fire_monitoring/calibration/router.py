from __future__ import annotations

import json
import math

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..auth.deps import get_current_user, get_db, require_admin
from ..cameras.router import CameraOut, camera_out
from ..models import Camera, Room, RoomCamera, User
from .extrinsics import agreed_worlds, detect_control_points
from .pdf import charuco_pdf, marker_pdf
from .service import (
    decode_image,
    write_board_extrinsics,
    write_extrinsics,
    write_intrinsics,
)

router = APIRouter(tags=["calibration"])


class DetectedMarker(BaseModel):
    marker_id: int
    pixel: tuple[float, float]
    world_m: tuple[float, float, float] | None = None


class DetectOut(BaseModel):
    markers: list[DetectedMarker]


class ControlPointIn(BaseModel):
    marker_id: int
    world_m: tuple[float, float, float]


def _value_error(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


def _landmark_groups(session: Session, camera_id: int) -> list[list[dict]]:
    room_ids = [
        row.room_id
        for row in session.query(RoomCamera).filter(RoomCamera.camera_id == camera_id)
    ]
    camera_ids = {camera_id}
    if room_ids:
        bound = session.query(RoomCamera).filter(RoomCamera.room_id.in_(room_ids)).all()
        camera_ids.update(row.camera_id for row in bound)
    groups = []
    for item_id in sorted(camera_ids):
        camera = session.get(Camera, item_id)
        if camera is None or not camera.calibration_json:
            continue
        groups.append(json.loads(camera.calibration_json).get("landmarks") or [])
    return groups


def _pdf(name: str, payload: bytes) -> Response:
    return Response(
        content=payload,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/calibration/boards/charuco")
def download_charuco(
    paper: str,
    _user: User = Depends(get_current_user),
) -> Response:
    try:
        payload = charuco_pdf(paper)
    except ValueError as exc:
        raise _value_error(exc) from exc
    return _pdf(f"charuco-{paper}.pdf", payload)


@router.get("/calibration/boards/markers")
def download_markers(
    paper: str,
    _user: User = Depends(get_current_user),
) -> Response:
    try:
        payload = marker_pdf(paper)
    except ValueError as exc:
        raise _value_error(exc) from exc
    return _pdf(f"markers-{paper}.pdf", payload)


@router.post("/cameras/{camera_id}/calibration/intrinsics", response_model=CameraOut)
async def calibrate_intrinsics(
    camera_id: int,
    paper: str = Form(),
    files: list[UploadFile] = File(),
    session: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> CameraOut:
    from ..cameras.router import _get_camera

    camera = _get_camera(session, camera_id)
    images = [decode_image(await item.read()) for item in files]
    try:
        write_intrinsics(camera, images, paper)
    except ValueError as exc:
        raise _value_error(exc) from exc
    session.commit()
    return camera_out(camera)


@router.post("/cameras/{camera_id}/calibration/detect", response_model=DetectOut)
async def detect_markers(
    camera_id: int,
    file: UploadFile = File(),
    session: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> DetectOut:
    from ..cameras.router import _get_camera

    _get_camera(session, camera_id)
    image = decode_image(await file.read())
    try:
        found = detect_control_points(image)
    except ValueError as exc:
        raise _value_error(exc) from exc
    known = agreed_worlds(_landmark_groups(session, camera_id))
    markers = [
        DetectedMarker(
            marker_id=item["marker_id"],
            pixel=tuple(item["pixel"]),
            world_m=known.get(item["marker_id"]),
        )
        for item in found
    ]
    return DetectOut(markers=markers)


@router.post("/cameras/{camera_id}/calibration/extrinsics", response_model=CameraOut)
async def calibrate_extrinsics(
    camera_id: int,
    request: Request,
    file: UploadFile = File(),
    points: str = Form(),
    session: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> CameraOut:
    from ..cameras.router import _get_camera

    camera = _get_camera(session, camera_id)
    try:
        payload = json.loads(points)
        parsed = [ControlPointIn.model_validate(item) for item in payload]
    except (json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="控制点表格无法解析") from exc
    if len(parsed) < 4:
        raise HTTPException(status_code=400, detail="至少需要 4 个控制点")
    worlds = {item.marker_id: item.world_m for item in parsed}
    if len(worlds) != len(parsed):
        raise HTTPException(status_code=400, detail="控制点编号重复")
    image = decode_image(await file.read())
    sigma = request.app.state.config.localization.landmark_sigma_px
    try:
        write_extrinsics(camera, image, worlds, sigma)
    except ValueError as exc:
        raise _value_error(exc) from exc
    session.commit()
    return camera_out(camera)


@router.post("/cameras/{camera_id}/calibration/board", response_model=CameraOut)
async def calibrate_board(
    camera_id: int,
    request: Request,
    paper: str = Form(),
    origin_x: float = Form(),
    origin_y: float = Form(),
    origin_z: float = Form(),
    yaw_deg: float = Form(0),
    file: UploadFile = File(),
    session: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> CameraOut:
    from ..cameras.router import _get_camera

    camera = _get_camera(session, camera_id)
    image = decode_image(await file.read())
    sigma = request.app.state.config.localization.landmark_sigma_px
    try:
        write_board_extrinsics(
            camera,
            image,
            paper,
            (origin_x, origin_y, origin_z),
            yaw_deg,
            sigma,
        )
    except ValueError as exc:
        raise _value_error(exc) from exc
    session.commit()
    return camera_out(camera)


@router.post("/rooms/{room_id}/calibration/board-origin", response_model=list[CameraOut])
def calibrate_room_board_origin(
    room_id: int,
    request: Request,
    paper: str = Form(),
    session: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> list[CameraOut]:
    """Use one stationary floor board as the common metric coordinate frame."""
    room = session.get(Room, room_id)
    if room is None:
        raise HTTPException(status_code=404, detail="教室不存在")
    if request.app.state.config.pump.enabled:
        raise HTTPException(status_code=409, detail="科研板坐标仅用于展示，请先关闭实体水泵")
    if room.floor_plan_json:
        raise HTTPException(status_code=409, detail="板坐标系不能覆盖已有平面图，请使用单独的演示教室")
    bindings = (
        session.query(RoomCamera).filter(RoomCamera.room_id == room_id).order_by(RoomCamera.slot).all()
    )
    if len(bindings) != 4 or len({binding.camera_id for binding in bindings}) != 4:
        raise HTTPException(status_code=409, detail="请先绑定四台不同摄像头")
    worker = request.app.state.worker
    if worker is None:
        raise HTTPException(status_code=409, detail="检测未运行")
    sigma = request.app.state.config.localization.landmark_sigma_px
    cameras = []
    for binding in bindings:
        camera = session.get(Camera, binding.camera_id)
        try:
            if camera is None:
                raise ValueError("摄像头不存在")
            image = decode_image(worker.latest_png(camera.id, max_age_seconds=2))
            result = write_board_extrinsics(
                camera, image, paper, (0.0, 0.0, 0.0), 0.0, sigma, coordinate_frame="research_board"
            )
            rms = result["extrinsics_reprojection_error_px"]
            if not math.isfinite(rms) or rms > 2.0:
                raise ValueError("外参重投影误差超过 2 px 或不可用，请重新拍摄")
        except (RuntimeError, ValueError) as exc:
            session.rollback()
            raise HTTPException(
                status_code=409, detail=f"第 {binding.slot} 路：{exc}；没有保存任何一路"
            ) from exc
        cameras.append(camera)
    session.commit()
    return [camera_out(camera) for camera in cameras]


@router.get("/cameras/{camera_id}/frame")
def grab_frame(
    camera_id: int,
    request: Request,
    session: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> Response:
    from ..cameras.router import _get_camera

    _get_camera(session, camera_id)
    worker = request.app.state.worker
    if worker is None:
        raise HTTPException(status_code=409, detail="检测未运行")
    try:
        payload = worker.latest_png(camera_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return Response(content=payload, media_type="image/png")
