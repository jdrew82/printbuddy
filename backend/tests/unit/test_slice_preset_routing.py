"""Presets and plate checks follow the engine that runs the slice.

The slicer can be overridden per request or per printer, so what is prepared
for the sidecar must not be decided by the global ``preferred_slicer``.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from backend.app.api.routes.library import _run_slicer_with_fallback
from backend.app.schemas.slicer import PresetRef, SliceRequest
from backend.app.services import slicer_api as slicer_api_module

URLS = {"bambu_studio": "http://bambu:3001", "orcaslicer": "http://orca:3003"}


async def _run(*, global_slicer, override=None, printer_slicer=None, bed_type=None):
    """Slice once; return the slicer given to each preset and the sidecar URL."""
    settings = {
        "preferred_slicer": global_slicer,
        "bambu_studio_api_url": URLS["bambu_studio"],
        "orcaslicer_api_url": URLS["orcaslicer"],
    }
    resolve = AsyncMock(return_value=json.dumps({"name": "x", "from": "User", "type": "machine"}))
    service = MagicMock()
    service.close = AsyncMock()
    service.slice_with_profiles = AsyncMock(
        return_value=slicer_api_module.SliceResult(
            content=b"G28\n", print_time_seconds=600, filament_used_g=12.0, filament_used_mm=4000.0
        )
    )
    service_cls = MagicMock(return_value=service)
    request = SliceRequest(
        printer_preset=PresetRef(source="local", id="1"),
        process_preset=PresetRef(source="local", id="2"),
        filament_presets=[PresetRef(source="local", id="3")],
        slicer=override,
        printer_id=7 if printer_slicer else None,
        bed_type=bed_type,
    )
    with (
        patch(
            "backend.app.api.routes.settings.get_setting",
            new=AsyncMock(side_effect=lambda _db, key: settings.get(key)),
        ),
        patch("backend.app.services.preset_resolver.resolve_preset_ref", new=resolve),
        patch.object(slicer_api_module, "SlicerApiService", new=service_cls),
        patch.object(slicer_api_module, "get_stall_timeout_seconds", new=AsyncMock(return_value=60.0)),
    ):
        await _run_slicer_with_fallback(
            SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(preferred_slicer=printer_slicer))),
            model_bytes=b"solid cube\nendsolid cube\n",
            model_filename="cube.stl",
            request=request,
            current_user_id=None,
        )
    return [c.kwargs["slicer"] for c in resolve.await_args_list], service_cls.call_args.args[0]


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"global_slicer": "bambu_studio", "override": "orcaslicer"}, "orcaslicer"),
        ({"global_slicer": "orcaslicer", "override": "bambu_studio"}, "bambu_studio"),
        ({"global_slicer": "bambu_studio", "printer_slicer": "orcaslicer"}, "orcaslicer"),
        ({"global_slicer": "orcaslicer"}, "orcaslicer"),
    ],
)
async def test_presets_are_resolved_for_the_engine_that_slices(kwargs, expected):
    slicers, url = await _run(**kwargs)

    assert slicers == [expected] * 3  # printer, process, filament
    assert url == URLS[expected]


async def test_orca_only_plate_is_allowed_when_overridden_to_orca():
    _, url = await _run(global_slicer="bambu_studio", override="orcaslicer", bed_type="Textured Cool Plate")

    assert url == URLS["orcaslicer"]


async def test_orca_only_plate_is_refused_when_overridden_to_bambu():
    with pytest.raises(HTTPException) as exc:
        await _run(global_slicer="orcaslicer", override="bambu_studio", bed_type="Textured Cool Plate")

    assert exc.value.status_code == 400
    assert "Textured Cool Plate" in exc.value.detail
