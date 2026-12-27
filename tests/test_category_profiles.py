"""Phase 4: category profiles, the generation planner, and how they reach the pipeline, the validator and the API."""

import math

import pytest
from fastapi.testclient import TestClient

from aro_studio.api.app import create_app
from aro_studio.app_context import build_context
from aro_studio.assets.taxonomy import CATEGORIES
from aro_studio.categories.planner import WORKFLOW, plan_generation
from aro_studio.categories.profiles import DEFAULT_QUALITY_WEIGHTS, CategoryProfile, all_profiles, get_profile
from aro_studio.config import Settings
from aro_studio.core.errors import StudioError
from aro_studio.processing.ai_pipeline import AIPipelineOptions, apply_category_profile
from tests.support import PlumbingEngine


def test_every_category_has_a_profile_with_sane_budgets():
    profs = all_profiles()
    assert {p.category for p in profs} == {c.id for c in CATEGORIES}
    for p in profs:
        assert 0 < p.target_triangles <= p.max_triangles, p.category
        assert p.texture_resolution in (512, 1024, 2048), p.category
        assert p.min_texel_density_px_m <= p.target_texel_density_px_m
        assert math.isclose(sum(p.quality_weights.values()), 100.0), p.category
        assert 0 < p.max_shape_change < 0.1


def test_vehicle_profiles_follow_the_group_and_keep_their_templates():
    keke, truck, car = get_profile("special_vehicle"), get_profile("heavy_truck"), get_profile("car")
    assert keke.templates == ("keke",) and truck.templates == ("titan480",) and car.templates == ()
    for p in (keke, truck, car):
        assert p.group == "vehicles" and p.texture_resolution == 2048 and "wheels" in p.separate_parts_needed
    assert keke.default_length_m == pytest.approx(2.65) and truck.default_length_m == pytest.approx(6.5)
    # props are cheaper than vehicles, and characters are honestly not supported yet
    assert get_profile("prop").max_triangles < car.max_triangles
    ch = get_profile("character")
    assert not ch.supported and not ch.allow_rebuild


def test_weights_default_to_the_spec_and_profiles_do_not_share_them():
    a, b = get_profile("car"), get_profile("prop")
    assert a.quality_weights == DEFAULT_QUALITY_WEIGHTS
    a.quality_weights["visual_quality"] = 99.0  # a mutable field must not leak into other profiles
    assert get_profile("prop").quality_weights == DEFAULT_QUALITY_WEIGHTS
    assert b.to_dict()["templates"] == []


def test_unknown_category_is_refused():
    with pytest.raises(StudioError):
        get_profile("spaceship")


@pytest.mark.parametrize(
    ("category", "has_image", "prefer", "strategy", "template"),
    [
        ("special_vehicle", True, False, "ai_reconstruct", None),
        ("special_vehicle", True, True, "procedural_template", "keke"),
        ("special_vehicle", False, False, "procedural_template", "keke"),
        ("heavy_truck", False, False, "procedural_template", "titan480"),
        ("car", False, False, "requires_user_input", None),
        ("car", True, True, "ai_reconstruct", None),  # no car template: the photo route, never a wrong template
        ("household_object", True, False, "ai_reconstruct", None),
        ("character", True, False, "not_supported_yet", None),
    ],
)
def test_planner_picks_an_honest_strategy(category, has_image, prefer, strategy, template):
    plan = plan_generation(category, has_reference_image=has_image, prefer_template=prefer)
    assert plan.strategy == strategy and plan.template == template
    assert plan.settings["max_triangles"] == get_profile(category).max_triangles
    assert len(plan.stages) == len(WORKFLOW)
    if strategy == "not_supported_yet":
        assert plan.state == "Not supported yet"


def test_planner_reports_a_missing_template_instead_of_inventing_one():
    plan = plan_generation("car", has_reference_image=True, template="keke")
    assert plan.strategy == "ai_reconstruct" and plan.template is None
    assert any("does not exist" in n for n in plan.notes)
    # the not-yet-built stage is shown as such, not hidden
    assert any(s["status"] == "not built yet" for s in plan.to_dict()["stages"])


def test_profile_fills_only_settings_left_at_their_defaults():
    opts, applied = apply_category_profile(AIPipelineOptions(), "prop")
    assert opts.target_triangles == 3_000 and opts.texture_resolution == 1024 and opts.tri_budget == 5_000
    assert applied["category"] == "prop" and applied["allow_rebuild"] is True

    opts, _ = apply_category_profile(AIPipelineOptions(), "special_vehicle")
    assert opts.texture_resolution == 2048 and opts.length_m == pytest.approx(2.65)

    # what the person chose wins, even when it equals the default value
    chosen = AIPipelineOptions(
        texture_resolution=1024, target_triangles=24_000, explicit_settings=frozenset({"texture_resolution"})
    )
    opts, applied = apply_category_profile(chosen, "heavy_truck")
    assert opts.texture_resolution == 1024 and "texture_resolution" not in applied
    # a supplied length is never replaced by the placeholder
    opts, _ = apply_category_profile(AIPipelineOptions(length_m=3.1, length_supplied=True), "special_vehicle")
    assert opts.length_m == pytest.approx(3.1)
    # an unknown category leaves everything as it was
    same, applied = apply_category_profile(AIPipelineOptions(), "spaceship")
    assert same == AIPipelineOptions() and applied == {}


def test_registering_a_profile_needs_no_pipeline_change():
    from aro_studio.categories import profiles

    saved = dict(profiles._REGISTRY)
    try:
        profiles.register_profile(CategoryProfile("prop", "environment", target_triangles=1_234, max_triangles=2_000))
        opts, _ = apply_category_profile(AIPipelineOptions(), "prop")
        assert opts.target_triangles == 1_234 and opts.tri_budget == 2_000
        with pytest.raises(StudioError):
            profiles.register_profile(CategoryProfile("spaceship", "other"))
    finally:
        profiles._REGISTRY.clear()
        profiles._REGISTRY.update(saved)


@pytest.fixture
def client(tmp_path):
    s = Settings(
        data_dir=tmp_path / "data",
        verified_model_licenses="plumbing_test_double",
        default_engine="plumbing_test_double",
    )
    ctx = build_context(s, engines=[PlumbingEngine()])
    yield TestClient(create_app(ctx))
    ctx.close()


def test_plan_route(client):
    r = client.get("/api/categories/special_vehicle/plan", params={"has_image": "false"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["plan"]["strategy"] == "procedural_template" and body["plan"]["template"] == "keke"
    assert body["profile"]["texture_resolution"] == 2048
    assert client.get("/api/categories/character/plan").json()["plan"]["strategy"] == "not_supported_yet"
    assert client.get("/api/categories/spaceship/plan").status_code in (400, 404, 422)


def _baked_texture_width(c, res) -> int:
    final = c.get(f"/api/versions/{res['final_version_id']}").json()
    return final["scene"]["manifest"]["textures"][0]["width"]


def test_convert_uses_the_profile_unless_the_person_chose(tmp_path):
    """End to end through /api/convert: a sign gets its profile's 512 px texture; a texture size the person sends wins."""
    from tests.test_api_integration import make_client, wait
    from tests.test_convert import post

    c, ctx = make_client(tmp_path)
    try:
        done = wait(c, post(c, category="sign", length_m="0.6").json()["job"]["job_id"], timeout=180)
        assert done["state"] == "COMPLETED", done.get("error")
        assert _baked_texture_width(c, done["result"]) == 512
        done = wait(
            c,
            post(c, category="sign", length_m="0.6", texture_resolution="1024").json()["job"]["job_id"],
            timeout=180,
        )
        assert done["state"] == "COMPLETED", done.get("error")
        assert _baked_texture_width(c, done["result"]) == 1024
    finally:
        ctx.close()
