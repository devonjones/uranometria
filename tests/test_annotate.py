import json
import pathlib

import pytest

pytest.importorskip("astropy")

from uranometria.annotate.field import dsos_in_field, sep_deg
from uranometria.annotate.solver import wcs_from_solution

# ASTAP's real solution for the M51 1411-sub drizzled stack (2026-07-14)
M51_SOLUTION = {
    "crval1": 202.51666,
    "crval2": 47.20639,
    "crpix1": 1936.0,
    "crpix2": 1096.0,
    "cd1_1": -0.00032993,
    "cd1_2": 0.00001020,
    "cd2_1": 0.00001023,
    "cd2_2": 0.00032992,
    "scale_arcsec_px": 1.188,
    "rotation_deg": 178.2,
    "solver": "ASTAP",
}


def test_dsos_in_field_m51():
    hits = dsos_in_field(202.5167, 47.2064, 0.7)
    names = {h["disp"] for h in hits}
    assert "M51" in names
    assert "NGC 5195" in names  # the companion
    assert all(h["sep_deg"] <= 0.7 for h in hits)
    assert hits[0]["disp"] in ("M51", "NGC 5194")  # sorted by separation


def test_dsos_in_field_dedupes_aliases():
    hits = dsos_in_field(202.5167, 47.2064, 0.5)
    # M51 and NGC 5194 are the same record under two keys; only one entry
    m51ish = [h for h in hits if abs(h["ra"] - 202.4696) < 0.01 and abs(h["dec"] - 47.1952) < 0.01]
    assert len(m51ish) == 1


def test_wcs_projection_roundtrip():
    wcs = wcs_from_solution(M51_SOLUTION, 3872, 2192)
    # the field center must project to the reference pixel
    x, y = wcs.wcs_world2pix([[M51_SOLUTION["crval1"], M51_SOLUTION["crval2"]]], 0)[0]
    assert x == pytest.approx(M51_SOLUTION["crpix1"] - 1, abs=0.01)
    assert y == pytest.approx(M51_SOLUTION["crpix2"] - 1, abs=0.01)
    # a point one arcminute away lands ~50px away at 1.188"/px
    x2, y2 = wcs.wcs_world2pix([[M51_SOLUTION["crval1"], M51_SOLUTION["crval2"] + 1 / 60]], 0)[0]
    d = ((x2 - x) ** 2 + (y2 - y) ** 2) ** 0.5
    assert d == pytest.approx(60 / 1.188, rel=0.01)


def test_sep_deg_wraps():
    assert sep_deg(359.9, 0, 0.1, 0) == pytest.approx(0.2, abs=1e-6)


def test_model_offline_and_links(monkeypatch, tmp_path):
    import uranometria.annotate.model as model

    monkeypatch.setattr(model, "solve", lambda image, **kw: dict(M51_SOLUTION))
    monkeypatch.setattr(model, "_image_size", lambda image: (3872, 2192))
    m = model.build_model(tmp_path / "fake.fit", allow_online=False)
    assert m["schema"] == 1
    kinds = {o["kind"] for o in m["objects"]}
    assert kinds == {"dso"}  # offline: no star queries
    m51 = next(o for o in m["objects"] if o["designation"] == "M51")
    assert 0 <= m51["x"] <= 3872 and 0 <= m51["y"] <= 2192
    assert m51["links"]["wikipedia"].endswith("Messier_51")
    assert "sim-id" in m51["links"]["simbad"]
    assert any("offline" in w for w in m["warnings"])
    out = model.write_model(m, tmp_path / "m.json")
    assert json.loads(pathlib.Path(out).read_text())["image"] == "fake.fit"


def test_solver_missing_binary(monkeypatch):
    from uranometria.annotate.solver import AstapError, solve

    monkeypatch.setenv("ASTAP_CLI", "/nonexistent/astap_cli")
    monkeypatch.setattr("shutil.which", lambda x: None)
    with pytest.raises(AstapError, match="astap_cli not found"):
        solve("whatever.fit")


# ---- pr-review-loop round 1 -------------------------------------------------


def _fake_astap(tmp_path, ini_body, exit_code=0):
    """A stand-in astap_cli that writes the given .ini next to -o base."""
    script = tmp_path / "fake_astap"
    script.write_text(
        "#!/bin/sh\n"
        'base=""\n'
        'prev=""\n'
        'for a in "$@"; do [ "$prev" = "-o" ] && base="$a"; prev="$a"; done\n'
        f'cat > "$base.ini" <<"INI"\n{ini_body}\nINI\n'
        f"exit {exit_code}\n"
    )
    script.chmod(0o755)
    return str(script)


SOLVED_INI = """PLTSOLVD=T
CRVAL1=202.51666
CRVAL2=47.20639
CRPIX1=1936.0
CRPIX2=1096.0
CD1_1=-0.00032993
CD1_2=0.00001020
CD2_1=0.00001023
CD2_2=0.00032992
CDELT2=0.00033
CROTA2=178.2"""


def test_solve_parses_fake_astap(tmp_path):
    from uranometria.annotate.solver import solve

    exe = _fake_astap(tmp_path, SOLVED_INI)
    sol = solve(tmp_path / "img.fit", astap=exe)
    assert sol["crval1"] == pytest.approx(202.51666)
    assert sol["scale_arcsec_px"] == pytest.approx(0.00033 * 3600, rel=1e-6)
    assert sol["solver"] == "ASTAP"


def test_solve_passes_quad_tolerance(monkeypatch, tmp_path):
    import uranometria.annotate.solver as solver

    exe = _fake_astap(tmp_path, SOLVED_INI)
    real_run, cmds = solver.subprocess.run, []

    def spy(cmd, **kw):
        cmds.append(cmd)
        return real_run(cmd, **kw)

    monkeypatch.setattr(solver.subprocess, "run", spy)
    solver.solve(tmp_path / "img.fit", astap=exe)
    solver.solve(tmp_path / "img.fit", astap=exe, tolerance=0.01)
    assert "-t" not in cmds[0]  # unset keeps ASTAP's default
    assert cmds[1][cmds[1].index("-t") + 1] == "0.01"


def test_solve_failure_paths(tmp_path):
    from uranometria.annotate.solver import AstapError, solve

    with pytest.raises(AstapError, match="plate solve failed"):
        solve(tmp_path / "i.fit", astap=_fake_astap(tmp_path, "PLTSOLVD=F\nERROR=no stars"))
    with pytest.raises(AstapError, match="unexpected solver output"):
        solve(tmp_path / "i.fit", astap=_fake_astap(tmp_path, "PLTSOLVD=T\nCRVAL1=abc"))
    noini = tmp_path / "noini"
    noini.write_text("#!/bin/sh\nexit 1\n")
    noini.chmod(0o755)
    with pytest.raises(AstapError, match="no result"):
        solve(tmp_path / "i.fit", astap=str(noini))


def test_scale_fallback_is_rotation_proof(monkeypatch, tmp_path):
    import math

    import uranometria.annotate.model as model

    rot = dict(M51_SOLUTION)
    del rot["scale_arcsec_px"]
    # 45-degree rotated CD matrix at 1.2"/px
    s = 1.2 / 3600.0
    c = math.cos(math.radians(45)) * s
    rot.update(cd1_1=c, cd1_2=c, cd2_1=-c, cd2_2=c)
    monkeypatch.setattr(model, "solve", lambda image, **kw: rot)
    monkeypatch.setattr(model, "_image_size", lambda image: (1000, 1000))
    m = model.build_model(tmp_path / "f.fit", allow_online=False)
    assert m["solved"]["scale_arcsec_px"] == pytest.approx(1.2, rel=1e-3)


def test_model_online_star_assembly(monkeypatch, tmp_path):
    import uranometria.annotate.model as model

    named = [
        {
            "designation": "HD 117815",
            "ra": 202.86,
            "dec": 47.27,
            "mag": 7.08,
            "band": "V",
            "sp_type": "A5",
            "dist_ly": 365,
        }
    ]
    field = [
        # duplicate of the named star within 3": must be skipped
        {
            "designation": "Gaia DR3 1",
            "ra": 202.86,
            "dec": 47.27,
            "mag": 7.1,
            "band": "G",
            "dist_ly": 365,
        },
        {
            "designation": "TYC 3463-582-1",
            "ra": 202.7,
            "dec": 47.1,
            "mag": 10.9,
            "band": "G",
            "dist_ly": 3196,
        },
        {
            "designation": "Gaia DR3 2",
            "ra": 202.4,
            "dec": 47.3,
            "mag": 12.0,
            "band": "G",
            "dist_ly": None,
        },
    ]
    monkeypatch.setattr(model, "solve", lambda image, **kw: dict(M51_SOLUTION))
    monkeypatch.setattr(model, "_image_size", lambda image: (3872, 2192))
    monkeypatch.setattr(model, "named_bright_stars", lambda *a, **k: named)
    monkeypatch.setattr(model, "stars_in_field", lambda *a, **k: field)
    m = model.build_model(tmp_path / "f.fit", allow_online=True, max_stars=15)
    stars = [o for o in m["objects"] if o["kind"] == "star"]
    assert [s["designation"] for s in stars] == [
        "HD 117815",
        "TYC 3463-582-1",
        "Gaia DR3 2",
    ]  # named first, Gaia-duplicate-of-named dropped
    assert stars[0]["named"] is True and stars[0]["type"] == "Star (A5)"
    assert stars[1]["key"] == 1 and stars[2]["key"] == 2
    assert m["solved"]["pixel_frame"] == "fits0"


def test_links_common_name_branch():
    from uranometria.annotate.model import _links

    links = _links("NGC 7380", "Wizard Nebula")
    assert links["wikipedia"] == "https://en.wikipedia.org/wiki/Wizard_Nebula"
    assert "NGC+7380" in links["simbad"]
    assert "wikipedia" not in _links("TYC 1-2-3")


def test_image_size_real_files(tmp_path):
    import numpy as np
    from astropy.io import fits
    from PIL import Image

    from uranometria.annotate.model import _image_size

    f = tmp_path / "t.fit"
    fits.PrimaryHDU(np.zeros((7, 9), dtype=np.uint8)).writeto(f)
    assert _image_size(f) == (9, 7)
    j = tmp_path / "t.jpg"
    Image.new("RGB", (11, 5)).save(j)
    assert _image_size(j) == (11, 5)


def test_cli_annotate_offline(monkeypatch, tmp_path):
    from click.testing import CliRunner

    import uranometria.annotate as annotate_pkg
    from uranometria.cli import main

    img = tmp_path / "stack.fit"
    img.write_bytes(b"fake")
    fake_model = {
        "schema": 1,
        "image": "stack.fit",
        "image_size": [10, 10],
        "solved": {
            "pixel_frame": "fits0",
            "center_ra": 1.0,
            "center_dec": 2.0,
            "scale_arcsec_px": 1.2,
            "fov_deg": [1.0, 0.5],
            "rotation_deg": 0.0,
            "solver": "ASTAP",
        },
        "generated": "2026-01-01T00:00:00+00:00",
        "objects": [{"kind": "dso", "designation": "M31"}],
        "warnings": ["offline: field stars omitted"],
    }
    monkeypatch.setattr(annotate_pkg, "build_model", lambda image, **kw: fake_model)
    result = CliRunner().invoke(main, ["annotate", str(img), "--offline"])
    assert result.exit_code == 0, result.output
    out = tmp_path / "stack.fit.annotations.json"  # default output name
    assert out.is_file()
    assert "1 DSOs, 0 stars" in result.output


def test_cli_annotate_quad_tolerance(monkeypatch, tmp_path):
    from click.testing import CliRunner

    import uranometria.annotate as annotate_pkg
    from uranometria.cli import main

    img = tmp_path / "stack.fit"
    img.write_bytes(b"fake")
    seen = {}

    def fake_build(image, **kw):
        seen.update(kw["solve_kwargs"])
        raise ValueError("stop here")

    monkeypatch.setattr(annotate_pkg, "build_model", fake_build)
    CliRunner().invoke(main, ["annotate", str(img), "--quad-tolerance", "0.01"])
    assert seen["tolerance"] == 0.01
    CliRunner().invoke(main, ["annotate", str(img)])
    assert seen["tolerance"] is None


def test_str_or_none_masks():
    import numpy as np

    from uranometria.annotate.field import _str_or_none

    assert _str_or_none("A5") == "A5"
    assert _str_or_none(None) is None
    assert _str_or_none("") is None
    assert _str_or_none("--") is None
    assert _str_or_none(np.ma.masked) is None  # stringifies to '--'


def test_cli_annotate_reports_value_errors(monkeypatch, tmp_path):
    from click.testing import CliRunner

    import uranometria.annotate as annotate_pkg
    from uranometria.cli import main

    img = tmp_path / "bad.fit"
    img.write_bytes(b"x")

    def boom(image, **kw):
        raise ValueError("no image data in bad.fit")

    monkeypatch.setattr(annotate_pkg, "build_model", boom)
    result = CliRunner().invoke(main, ["annotate", str(img)])
    assert result.exit_code != 0
    assert "no image data" in result.output
    assert "Traceback" not in result.output


def test_cli_annotate_reports_os_errors(monkeypatch, tmp_path):
    from click.testing import CliRunner

    import uranometria.annotate as annotate_pkg
    from uranometria.cli import main

    img = tmp_path / "locked.fit"
    img.write_bytes(b"x")

    def boom(image, **kw):
        raise OSError("permission denied reading locked.fit")

    monkeypatch.setattr(annotate_pkg, "build_model", boom)
    result = CliRunner().invoke(main, ["annotate", str(img)])
    assert result.exit_code != 0
    assert "permission denied" in result.output
    assert "Traceback" not in result.output


# ---- PNG renderer (uranometria-2) ------------------------------------------


def _tiny_model(w=80, h=60):
    return {
        "schema": 1,
        "image": "tiny.jpg",
        "image_size": [w, h],
        "solved": {
            "pixel_frame": "fits0",
            # rendered onto a raster (cross-frame flip), this CD is standard
            # chirality; negate its first column to exercise the MIRRORED tag
            "cd": [[-0.00033, 0.00001], [0.00001, 0.00033]],
            "center_ra": 202.5,
            "center_dec": 47.2,
            "scale_arcsec_px": 1.19,
            "fov_deg": [0.03, 0.02],
            "rotation_deg": 178.0,
            "solver": "ASTAP",
        },
        "generated": "2026-01-01T00:00:00+00:00",
        "objects": [
            {
                "kind": "dso",
                "designation": "M51",
                "name": "Whirlpool Galaxy",
                "type": "Galaxy",
                "ra": 202.47,
                "dec": 47.2,
                "x": 30.0,
                "y": 25.0,
                "links": {},
            },
            {
                "kind": "star",
                "named": True,
                "designation": "HD 1",
                "type": "Star (A5)",
                "ra": 202.6,
                "dec": 47.3,
                "x": 60.0,
                "y": 15.0,
                "mag": 7.0,
                "band": "V",
                "dist_ly": 326,
                "links": {},
            },
            {
                "kind": "star",
                "named": False,
                "key": 1,
                "designation": "TYC 1-2-3",
                "ra": 202.4,
                "dec": 47.1,
                "x": 20.0,
                "y": 45.0,
                "mag": 10.5,
                "band": "G",
                "dist_ly": 1631,
                "links": {},
            },
        ],
        "warnings": [],
    }


def test_compass_vectors():
    from uranometria.annotate.render_png import compass_vectors

    # identity CD: +y pixel = +north, +x pixel = +east IN ARRAY SPACE.
    # With origin='upper' display, +y renders downward, so such an image
    # correctly shows its N arrow pointing down — not a sign error.
    north, east = compass_vectors([[1e-4, 0.0], [0.0, 1e-4]])
    assert north == pytest.approx((0.0, 1.0))
    assert east == pytest.approx((1.0, 0.0))
    # mirrored x (typical sky image): east flips, north stays
    north, east = compass_vectors([[-1e-4, 0.0], [0.0, 1e-4]])
    assert north == pytest.approx((0.0, 1.0))
    assert east == pytest.approx((-1.0, 0.0))


def test_dso_color_classes():
    from uranometria.annotate.render_png import COLORS, dso_color

    assert dso_color("Galaxy") == COLORS["galaxy"]
    assert dso_color("Planetary nebula") == COLORS["planetary"]
    assert dso_color("Emission nebula (H II)") == COLORS["emission"]
    assert dso_color("Dark nebula") == COLORS["dark"]
    assert dso_color("Open cluster") == COLORS["cluster"]
    # In the annotator, Cl+N reads as the cluster: the Sharpless nebula is
    # separately labeled (NGC 7380 orange beside Sh2-142 pink)
    assert dso_color("Cluster + nebula") == COLORS["cluster"]


def test_render_png_smoke(tmp_path):
    from PIL import Image

    from uranometria.annotate.render_png import render_png

    img = tmp_path / "tiny.jpg"
    Image.new("RGB", (80, 60), (8, 10, 24)).save(img)
    out = tmp_path / "tiny_annotated.png"
    render_png(_tiny_model(), img, out)
    with Image.open(out) as rendered:
        w, h = rendered.size
    assert w > 80  # legend panel added
    assert h >= 59


def test_render_png_size_mismatch(tmp_path):
    from PIL import Image

    from uranometria.annotate.render_png import render_png

    img = tmp_path / "wrong.jpg"
    Image.new("RGB", (50, 50)).save(img)
    with pytest.raises(ValueError, match="same image"):
        render_png(_tiny_model(), img, tmp_path / "x.png")


def test_raster_model_uses_raster_frame(monkeypatch, tmp_path):
    """JPEG-solved models convert ASTAP's bottom-up y into the raster's own
    top-down frame (the NGC 7380 mirrored-circles bug)."""
    import uranometria.annotate.model as model

    H = 2192
    monkeypatch.setattr(model, "solve", lambda image, **kw: dict(M51_SOLUTION))
    monkeypatch.setattr(model, "_image_size", lambda image: (3872, H))

    fits_m = model.build_model(tmp_path / "img.fit", allow_online=False)
    jpg_m = model.build_model(tmp_path / "img.jpg", allow_online=False)
    assert fits_m["solved"]["pixel_frame"] == "fits0"
    assert jpg_m["solved"]["pixel_frame"] == "raster0"

    f = {o["designation"]: o for o in fits_m["objects"]}
    j = {o["designation"]: o for o in jpg_m["objects"]}
    for name in f:
        assert j[name]["x"] == pytest.approx(f[name]["x"])
        assert j[name]["y"] == pytest.approx((H - 1) - f[name]["y"], abs=0.11)
    # CD y-column negated so the compass renders truthfully in the new frame
    assert jpg_m["solved"]["cd"][0][1] == pytest.approx(-fits_m["solved"]["cd"][0][1])
    assert jpg_m["solved"]["cd"][1][1] == pytest.approx(-fits_m["solved"]["cd"][1][1])


def test_cli_annotate_png_import_error(monkeypatch, tmp_path):
    from click.testing import CliRunner

    import uranometria.annotate as annotate_pkg
    import uranometria.annotate.render_png as rp
    from uranometria.cli import main

    img = tmp_path / "s.fit"
    img.write_bytes(b"x")
    monkeypatch.setattr(annotate_pkg, "build_model", lambda image, **kw: _tiny_model())

    def no_mpl(*a, **k):
        raise ImportError("No module named 'matplotlib'")

    monkeypatch.setattr(rp, "render_png", no_mpl)
    result = CliRunner().invoke(main, ["annotate", str(img), "--offline", "--png"])
    assert result.exit_code != 0
    assert "[annotate] extra" in result.output
    assert "Traceback" not in result.output


# ---- PR #3 review round 1 ---------------------------------------------------


def test_hms_dms_carry():
    from uranometria.annotate.render_png import _dms, _hms

    assert _hms(0.249975) == "00h01m00s"  # carries, not 00h00m60s
    assert _hms(359.9999) == "00h00m00s"  # wraps at 24h
    assert _hms(202.51666) == "13h30m04s"
    assert _dms(10.34999) == "+10°21′00″"  # carries, not 10°20′60″
    assert _dms(-5.39) == "−5°23′24″"


def test_short_desig():
    from uranometria.annotate.render_png import _short_desig

    assert _short_desig("TYC 3463-582-1") == "TYC 3463-582-1"
    short = _short_desig("Gaia DR3 2062360626011542272")
    assert len(short) <= 20 and short.startswith("Gaia …") and short.endswith("2272")
    assert len(_short_desig("X" * 30)) == 20


def test_needs_flip():
    from uranometria.annotate.render_png import needs_flip

    assert needs_flip("fits0", "a.jpg") is True  # fits model onto raster export
    assert needs_flip("fits0", "a.fit") is False
    assert needs_flip("raster0", "a.jpg") is False
    assert needs_flip("raster0", "a.fits") is True
    assert needs_flip(None, "a.fit") is False  # pre-0.5 models default to fits0


def test_default_title_picks_nearest_dso():
    from uranometria.annotate.render_png import _default_title

    m = _tiny_model()
    m["objects"].append(
        {
            "kind": "dso",
            "designation": "IC 999",
            "name": None,
            "type": "Galaxy",
            "ra": 1,
            "dec": 1,
            "x": 41.0,
            "y": 31.0,
            "links": {},
        }
    )
    # IC 999 sits at the exact center (80x60 image): it wins over M51 at (30,25)
    assert _default_title(m) == "IC 999"
    m["objects"] = [o for o in m["objects"] if o["designation"] != "IC 999"]
    assert _default_title(m) == "M51 / Whirlpool Galaxy"


def test_render_fits_branch_and_no_cd(tmp_path):
    import numpy as np
    from astropy.io import fits
    from PIL import Image

    from uranometria.annotate.render_png import render_png

    rng = np.random.default_rng(7)
    data = (rng.random((3, 60, 80)) * 1000).astype("float32")  # RGB planes
    f = tmp_path / "t.fit"
    fits.PrimaryHDU(data).writeto(f)
    m = _tiny_model()
    m["image"] = "t.fit"
    del m["solved"]["cd"]  # pre-0.5 model: compass silently skipped
    out = tmp_path / "t_annotated.png"
    render_png(m, f, out)
    with Image.open(out) as im:
        assert im.size[0] > 80


def test_cli_render_command(tmp_path):
    import json

    from click.testing import CliRunner
    from PIL import Image

    from uranometria.cli import main

    img = tmp_path / "tiny.jpg"
    Image.new("RGB", (80, 60), (5, 5, 20)).save(img)
    model_path = tmp_path / "m.json"
    m = _tiny_model()
    m["solved"]["pixel_frame"] = "raster0"  # matches the jpg: no flip
    model_path.write_text(json.dumps(m))
    result = CliRunner().invoke(main, ["render", str(model_path), str(img)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "tiny_annotated.png").is_file()  # default output name


def test_cli_annotate_png_success(monkeypatch, tmp_path):
    from click.testing import CliRunner
    from PIL import Image

    import uranometria.annotate as annotate_pkg
    from uranometria.cli import main

    img = tmp_path / "tiny.jpg"
    Image.new("RGB", (80, 60), (5, 5, 20)).save(img)
    m = _tiny_model()
    m["solved"]["pixel_frame"] = "raster0"
    monkeypatch.setattr(annotate_pkg, "build_model", lambda image, **kw: m)
    result = CliRunner().invoke(main, ["annotate", str(img), "--offline", "--png"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "tiny_annotated.png").is_file()


def test_cli_annotate_html_success(monkeypatch, tmp_path):
    from click.testing import CliRunner
    from PIL import Image

    import uranometria.annotate as annotate_pkg
    from uranometria.cli import main

    img = tmp_path / "tiny.jpg"
    Image.new("RGB", (80, 60), (5, 5, 20)).save(img)
    m = _tiny_model()
    m["solved"]["pixel_frame"] = "raster0"
    monkeypatch.setattr(annotate_pkg, "build_model", lambda image, **kw: m)
    result = CliRunner().invoke(
        main, ["annotate", str(img), "--offline", "--html", "--label-scale", "2.0"]
    )
    assert result.exit_code == 0, result.output
    page = (tmp_path / "tiny_annotated.html").read_text()
    assert "buildAnnotationUI" in page
    assert "labelScale: 2.0" in page  # --label-scale reaches the page


def test_dso_distances_batch_single_request(monkeypatch):
    from astropy.table import MaskedColumn, Table

    import uranometria.annotate.field as field

    calls = []
    batch = Table(
        {
            "user_specified_id": ["ODD", "ODD", "ODD", "EVEN", "EVEN", "EVEN", "STRAY"],
            "mesdistance.dist": MaskedColumn(
                [3.0, 1.0, 2.0, 2.0, 4.0, 9.0, 5.0],
                mask=[False, False, False, False, False, True, False],
            ),
            "mesdistance.unit": ["pc", "pc", "pc", "kpc", "kpc", "kpc", "pc"],
        }
    )

    class FakeSimbad:
        def add_votable_fields(self, *a, **k):
            pass

        def query_objects(self, desigs):
            calls.append(list(desigs))
            return batch

        def query_object(self, desig):
            raise AssertionError("batch path must not fall back")

    import astroquery.simbad

    monkeypatch.setattr(astroquery.simbad, "Simbad", FakeSimbad)
    out = field.dso_distances(["ODD", "EVEN"])
    assert calls == [["ODD", "EVEN"]]  # exactly one request
    assert out["ODD"] == 2.0 * 3.26156  # median of three
    assert out["EVEN"] == 4.0 * 3261.56  # masked row dropped, upper median
    assert "STRAY" not in out  # ids we never asked about are ignored


def test_dso_distances_empty_list_makes_no_requests(monkeypatch):
    import builtins

    import uranometria.annotate.field as field

    real_import = builtins.__import__

    def guard(name, *a, **k):
        if name.startswith("astroquery"):
            raise AssertionError("empty input must not touch astroquery at all")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", guard)
    assert field.dso_distances([]) == {}


def test_dso_distances_batch_falls_back_serial(monkeypatch):
    from astropy.table import Table

    import uranometria.annotate.field as field

    serial = {
        "A": Table({"mesdistance.dist": [2.0], "mesdistance.unit": ["pc"]}),
    }

    class FakeSimbad:
        def add_votable_fields(self, *a, **k):
            pass

        def query_objects(self, desigs):
            raise RuntimeError("TAP down")

        def query_object(self, desig):
            return serial.get(desig)

    import astroquery.simbad

    monkeypatch.setattr(astroquery.simbad, "Simbad", FakeSimbad)
    out = field.dso_distances(["A", "B"])
    assert out == {"A": 2.0 * 3.26156}


def test_dso_distances_median(monkeypatch):
    from astropy.table import Table

    import uranometria.annotate.field as field

    tables = {
        # three usable pc rows -> median is the middle value (2 pc);
        # the None row cannot float() and is dropped by _distance_ly
        "ODD": Table(
            {
                "mesdistance.dist": [3.0, 1.0, 2.0, None],
                "mesdistance.unit": ["pc", "pc", "pc", "pc"],
            }
        ),
        # four rows: one masked, one junk unit; two usable -> len//2 picks
        # the upper of the two (4 kpc)
        "EVEN": Table(
            {
                "mesdistance.dist": [2.0, 4.0, 9.0, 1.0],
                "mesdistance.unit": ["kpc", "kpc", "furlongs", "kpc"],
            },
            masked=True,
        ),
        "EMPTY": Table({"mesdistance.dist": [], "mesdistance.unit": []}),
    }
    tables["EVEN"]["mesdistance.dist"].mask = [False, False, False, True]

    class FakeSimbad:
        def add_votable_fields(self, *a, **k):
            pass

        def query_objects(self, desigs):
            return None  # push the median test down the serial path

        def query_object(self, desig):
            return tables.get(desig)

    import astroquery.simbad

    monkeypatch.setattr(astroquery.simbad, "Simbad", FakeSimbad)
    out = field.dso_distances(["ODD", "EVEN", "EMPTY", "UNKNOWN"])
    assert out["ODD"] == 2.0 * 3.26156
    assert out["EVEN"] == 4.0 * 3261.56  # masked row and junk unit dropped
    assert "EMPTY" not in out and "UNKNOWN" not in out


def test_sharpless_duplicate_merged_into_ic():
    from uranometria.annotate.field import dsos_in_field

    # AE Aurigae field: IC 405 and Sh2-229 are the same nebula, 6.8' apart
    # between the two catalogs
    hits = dsos_in_field(79.108, 34.32, 0.75)
    disps = [h["disp"] for h in hits]
    assert "IC 405" in disps
    assert "Sh2-229" not in disps
    ic405 = next(h for h in hits if h["disp"] == "IC 405")
    assert "Sh2-229" in ic405["aliases"]
    assert ic405["type"] == "Emission nebula (H II)"  # the more specific class


def test_sharpless_merge_is_order_independent():
    from uranometria.annotate.field import dsos_in_field

    # frame centered on Sh2-229's cataloged position: the Sharpless entry is
    # now nearest the center, and the fold must still find its IC host
    hits = dsos_in_field(79.079116, 34.463366, 0.75)
    disps = [h["disp"] for h in hits]
    assert "Sh2-229" not in disps
    ic405 = next(h for h in hits if h["disp"] == "IC 405")
    assert "Sh2-229" in ic405["aliases"]


def test_sharpless_merge_respects_radius_and_z():
    from uranometria.annotate.field import _merge_sharpless_duplicates

    def hit(disp, ra, dec, type_, z=None, sep=0.1):
        return {
            "disp": disp,
            "ra": ra,
            "dec": dec,
            "type": type_,
            "z": z,
            "aliases": [],
            "sep_deg": sep,
        }

    # host 30' away: outside the 12' radius, both stay standalone
    far = _merge_sharpless_duplicates(
        [hit("IC 1", 100.0, 30.0, "Nebula"), hit("Sh2-1", 100.0, 30.5, "Emission nebula (H II)")]
    )
    assert sorted(h["disp"] for h in far) == ["IC 1", "Sh2-1"]
    assert all(h["aliases"] == [] for h in far)

    # in radius: merged, and the host inherits z only when it has none
    near = _merge_sharpless_duplicates(
        [
            hit("IC 1", 100.0, 30.0, "Nebula", z=None),
            hit("Sh2-1", 100.0, 30.1, "Emission nebula (H II)", z=0.001),
        ]
    )
    assert len(near) == 1 and near[0]["z"] == 0.001

    kept = _merge_sharpless_duplicates(
        [
            hit("IC 1", 100.0, 30.0, "Nebula", z=0.002),
            hit("Sh2-1", 100.0, 30.1, "Emission nebula (H II)", z=0.001),
        ]
    )
    assert kept[0]["z"] == 0.002


def test_alias_retry_skipped_when_primary_succeeds(monkeypatch, tmp_path):
    import uranometria.annotate.model as model

    monkeypatch.setattr(model, "solve", lambda image, **kw: dict(M51_SOLUTION))
    monkeypatch.setattr(model, "_image_size", lambda image: (3872, 2192))
    monkeypatch.setattr(model, "named_bright_stars", lambda *a, **k: [])
    monkeypatch.setattr(model, "stars_in_field", lambda *a, **k: [])
    monkeypatch.setattr(
        model,
        "dsos_in_field",
        lambda *a, **k: [
            {
                "disp": "IC 405",
                "common": "",
                "type": "Emission nebula (H II)",
                "constellation": "",
                "ra": 202.5,
                "dec": 47.2,
                "z": None,
                "aliases": ["Sh2-229"],
                "sep_deg": 0.0,
            }
        ],
    )
    calls = []

    def fake_distances(desigs):
        calls.append(list(desigs))
        return {"IC 405": 2381}

    monkeypatch.setattr(model, "dso_distances", fake_distances)
    m = model.build_model(tmp_path / "f.fit", allow_online=True)
    dso = next(o for o in m["objects"] if o["kind"] == "dso")
    assert dso["dist_ly"] == 2381
    assert calls == [["IC 405"]]  # no alias retry when the primary answered


def test_mirrored_tag_drawn_only_for_mirrored_cd(tmp_path):
    import numpy as np
    from PIL import Image

    from uranometria.annotate.render_png import render_png

    def amber_pixels(path):
        arr = np.asarray(Image.open(path).convert("RGB")).astype(int)
        target = np.array([255, 213, 79])  # the MIRRORED tag color
        return int((np.abs(arr - target).sum(axis=-1) < 90).sum())

    img = tmp_path / "t.jpg"
    Image.new("RGB", (80, 60), (5, 5, 20)).save(img)

    m = _tiny_model()  # rendered cross-frame, the fixture CD is standard
    m["objects"] = [m["objects"][0]]  # DSO only: no amber star circles
    out_plain = tmp_path / "plain.png"
    render_png(m, img, out_plain)

    m2 = _tiny_model()
    m2["objects"] = [m2["objects"][0]]
    (a, b), (c, d) = m2["solved"]["cd"]
    m2["solved"]["cd"] = [[-a, b], [-c, d]]  # negate first column: mirrored
    out_mirrored = tmp_path / "mirrored.png"
    render_png(m2, img, out_mirrored)

    assert amber_pixels(out_mirrored) > amber_pixels(out_plain)
    assert amber_pixels(out_plain) == 0  # no tag on a standard frame


def test_mirrored_tag_stays_on_canvas_when_bisector_points_right(tmp_path):
    import math

    import numpy as np
    from PIL import Image

    from uranometria.annotate.render_png import render_png

    # mirrored frame rotated 45 degrees: the arms' bisector points +x, so
    # the tag goes toward -x, the worst case for left-edge clipping
    img = tmp_path / "t.jpg"
    Image.new("RGB", (800, 600), (5, 5, 20)).save(img)
    m = _tiny_model(800, 600)
    m["solved"]["pixel_frame"] = "raster0"
    m["objects"] = [m["objects"][0]]  # DSO only: no amber star circles
    s2 = 0.0006 / math.sqrt(2)
    m["solved"]["cd"] = [[s2, s2], [s2, -s2]]
    out = tmp_path / "o.png"
    render_png(m, img, out)
    arr = np.asarray(Image.open(out).convert("RGB")).astype(int)
    target = np.array([255, 213, 79])
    ys, xs = np.where(np.abs(arr - target).sum(axis=-1) < 90)
    assert len(xs) > 0
    assert xs.min() >= 1  # nothing bleeds off the left edge
    assert xs.max() - xs.min() >= 50  # the full word rendered, not "RORED"


def test_sharpless_complex_merges_one_to_one():
    from uranometria.annotate.field import dsos_in_field

    # Sh2-254..258 cluster around IC 2162: only the nearest pair merges
    # (IC 2162 is Sh2-255); the other four are distinct H II regions
    hits = dsos_in_field(93.6, 17.99, 0.6)
    ic = next(h for h in hits if h["disp"] == "IC 2162")
    assert ic["aliases"] == ["Sh2-255"]
    disps = [h["disp"] for h in hits]
    for stand_alone in ("Sh2-254", "Sh2-256", "Sh2-257", "Sh2-258"):
        assert stand_alone in disps


def test_sharpless_never_hosts_sharpless():
    from uranometria.annotate.field import _merge_sharpless_duplicates

    # two Sharpless entries 4.8' apart and no NGC/IC entry anywhere: both
    # must survive standalone — a Sharpless entry is never a merge host
    hits = [
        {
            "disp": "Sh2-1",
            "ra": 100.0,
            "dec": 30.0,
            "type": "Emission nebula (H II)",
            "z": None,
            "aliases": [],
            "sep_deg": 0.1,
        },
        {
            "disp": "Sh2-2",
            "ra": 100.0,
            "dec": 30.08,
            "type": "Emission nebula (H II)",
            "z": None,
            "aliases": [],
            "sep_deg": 0.2,
        },
    ]
    out = _merge_sharpless_duplicates(hits)
    assert sorted(h["disp"] for h in out) == ["Sh2-1", "Sh2-2"]
    assert all(h["aliases"] == [] for h in out)


def test_dark_nebula_never_hosts_sharpless():
    from uranometria.annotate.field import dsos_in_field

    # Horsehead field: Sh2-277 belongs to IC 434 (H II region), not to the
    # dark nebula B33 sitting 3.9' away
    hits = dsos_in_field(85.25, -2.45, 0.6)
    ic434 = next(h for h in hits if h["disp"] == "IC 434")
    b33 = next(h for h in hits if h["disp"] == "B33")
    assert "Sh2-277" in ic434["aliases"]
    assert ic434["type"] == "H II region"  # specific type not overwritten
    assert b33["aliases"] == [] and b33["type"] == "Dark nebula"


def test_cluster_nebula_pair_stays_separate():
    from uranometria.annotate.field import dsos_in_field

    # NGC 7380 (cluster+nebula) and Sh2-142: distinct centroids, both kept
    hits = dsos_in_field(341.75, 58.13, 0.75)
    disps = [h["disp"] for h in hits]
    assert "NGC 7380" in disps
    assert "Sh2-142" in disps


def test_mirrored_display_detection():
    from uranometria.annotate.render_png import mirrored_display

    # screen coords, y down; un-mirrored sky turns CCW from N to E
    assert not mirrored_display((0, -1), (-1, 0))  # N up, E left: normal
    assert not mirrored_display((0, 1), (1, 0))  # N down, E right: rotated
    assert mirrored_display((0, -1), (1, 0))  # N up, E right: mirrored
    assert mirrored_display((0, 1), (-1, 0))  # N down, E left: mirrored


def test_distance_reaches_object_via_alias(monkeypatch, tmp_path):
    import uranometria.annotate.model as model

    monkeypatch.setattr(model, "solve", lambda image, **kw: dict(M51_SOLUTION))
    monkeypatch.setattr(model, "_image_size", lambda image: (3872, 2192))
    monkeypatch.setattr(model, "named_bright_stars", lambda *a, **k: [])
    monkeypatch.setattr(model, "stars_in_field", lambda *a, **k: [])
    monkeypatch.setattr(
        model,
        "dsos_in_field",
        lambda *a, **k: [
            {
                "disp": "IC 405",
                "common": "Flaming Star Nebula",
                "type": "Emission nebula (H II)",
                "constellation": "Aur",
                "ra": 202.5,
                "dec": 47.2,
                "z": None,
                "aliases": ["Sh2-229"],
                "sep_deg": 0.0,
            }
        ],
    )
    calls = []

    def fake_distances(desigs):
        calls.append(list(desigs))
        return {"Sh2-229": 2381} if "Sh2-229" in desigs else {}

    monkeypatch.setattr(model, "dso_distances", fake_distances)
    m = model.build_model(tmp_path / "f.fit", allow_online=True)
    dso = next(o for o in m["objects"] if o["kind"] == "dso")
    assert dso["designation"] == "IC 405"
    assert dso["dist_ly"] == 2381  # found under the alias
    assert calls == [["IC 405"], ["Sh2-229"]]


def test_propagate_direction_and_projection():
    import math

    import pytest

    from uranometria.annotate.field import GAIA_EPOCH, _propagate, sep_deg

    # Groombridge 1830 (Gaia DR3): pmRA* 4003 mas/yr, pmDE -5815 mas/yr.
    ra, dec = 178.232, 37.719
    dt = 1991.4 - GAIA_EPOCH
    ra2, dec2 = _propagate(ra, dec, 4003.0, -5815.0, dt)
    # direction and cos projection pinned exactly: going BACK to 1991,
    # RA decreases (positive pmRA*, negative dt) and dec increases
    assert ra2 - ra == pytest.approx(4003.0 * dt / 3.6e6 / math.cos(math.radians(dec)))
    assert dec2 - dec == pytest.approx(-5815.0 * dt / 3.6e6)
    assert ra2 < ra and dec2 > dec
    moved = sep_deg(ra, dec, ra2, dec2) * 3600
    assert 168 < moved < 180  # the ~171 arcsec the ticket measured live


def test_propagate_leaves_ra_alone_at_the_pole():
    from uranometria.annotate.field import _propagate

    ra2, dec2 = _propagate(10.0, 89.999, 5000.0, -3000.0, -25.0)
    assert ra2 == 10.0  # linear RA shift is meaningless there
    assert dec2 != 89.999  # dec still moves


def test_tycho_match_uses_per_star_epochs(monkeypatch):
    import math

    from astropy.table import MaskedColumn, Table

    import uranometria.annotate.field as field
    from uranometria.annotate.field import sep_deg

    # Groombridge 1830's real numbers: Gaia J2016 position/pm, Tycho row
    # observed at EpRA 1991.88 / EpDE 1991.79. The Tycho position is
    # computed with independent inline arithmetic, not _propagate.
    ra, dec = 178.232, 37.719
    pmra, pmde = 4003.0, -5815.0
    ep_ra, ep_de = 1991.88, 1991.79
    tra = ra + pmra * (ep_ra - 2016.0) / 3.6e6 / math.cos(math.radians(dec))
    tdec = dec + pmde * (ep_de - 2016.0) / 3.6e6

    # non-vacuous: a fixed catalog-mean epoch would MISS this row by > 2"
    mid_ra = ra + pmra * (1991.25 - 2016.0) / 3.6e6 / math.cos(math.radians(dec))
    mid_de = dec + pmde * (1991.25 - 2016.0) / 3.6e6
    assert sep_deg(mid_ra, mid_de, tra, tdec) * 3600 > 2

    gaia_tbl = Table(
        {
            "Source": [1234, 5678],
            "RA_ICRS": [ra, 178.9],
            "DE_ICRS": [dec, 37.9],
            "Gmag": [6.4, 9.0],
            "Plx": [109.0, 2.0],
            "e_Plx": [0.02, 0.1],
            "pmRA": MaskedColumn([pmra, 0.0], mask=[False, True]),
            "pmDE": MaskedColumn([pmde, 0.0], mask=[False, True]),
        }
    )
    tycho_tbl = Table(
        {
            "TYC1": [3014],
            "TYC2": [574],
            "TYC3": [1],
            "RA(ICRS)": [tra],
            "DE(ICRS)": [tdec],
            "VTmag": [6.6],
            "EpRA-1990": [ep_ra - 1990.0],
            "EpDE-1990": [ep_de - 1990.0],
        }
    )

    class FakeVizier:
        def __init__(self, catalog=None, **kw):
            self.catalog = catalog

        def query_region(self, center, radius=None):
            return [gaia_tbl if self.catalog == "I/355/gaiadr3" else tycho_tbl]

    import astroquery.vizier

    monkeypatch.setattr(astroquery.vizier, "Vizier", FakeVizier)
    stars = field.stars_in_field(ra, dec, 0.5)
    by_desig = {s["designation"]: s for s in stars}
    assert "TYC 3014-574-1" in by_desig  # matched at per-star epochs
    assert "Gaia DR3 5678" in by_desig  # masked pm: kept, unmatched, no crash
    assert all("_pm" not in s for s in stars)  # temp key never reaches models


def test_dso_aliases_collected():
    from uranometria.annotate.field import dsos_in_field

    hits = dsos_in_field(202.5167, 47.2064, 0.3)
    m51 = next(h for h in hits if h["disp"] == "M51")
    assert "NGC 5194" in m51["aliases"]


def test_load_image_edge_cases(tmp_path):
    import numpy as np
    from astropy.io import fits

    from uranometria.annotate.render_png import _load_image

    # (1, H, W) singleton cube squeezes to mono
    f1 = tmp_path / "mono.fit"
    fits.PrimaryHDU(np.ones((1, 5, 8), dtype="float32")).writeto(f1)
    assert _load_image(f1).shape == (5, 8)
    # NaN borders (drizzle edges) don't poison the stretch
    data = np.ones((6, 9), dtype="float32")
    data[0, :] = np.nan
    data[2, 3] = 50.0
    f2 = tmp_path / "nan.fit"
    fits.PrimaryHDU(data).writeto(f2)
    out = _load_image(f2)
    assert np.isfinite(out).all()
    # header-only FITS reports a clear error
    f3 = tmp_path / "empty.fit"
    fits.PrimaryHDU().writeto(f3)
    with pytest.raises(ValueError, match="no image data"):
        _load_image(f3)


def test_render_applies_cross_frame_flip(tmp_path):
    """A fits0 model composited onto a JPEG must draw at flipped y — pins the
    render-time flip block itself, not just the needs_flip helper."""
    import numpy as np
    from PIL import Image

    from uranometria.annotate.render_png import render_png

    W, H = 200, 150
    img = tmp_path / "t.jpg"
    Image.new("RGB", (W, H), (0, 0, 0)).save(img)
    m = _tiny_model(W, H)
    m["image"] = "t.jpg"
    m["solved"]["pixel_frame"] = "fits0"  # jpg target => flip must apply
    m["objects"] = [
        {
            "kind": "star",
            "named": False,
            "key": 1,
            "designation": "T",
            "ra": 0.0,
            "dec": 0.0,
            "x": 40.0,
            "y": 20.0,
            "mag": 10.0,
            "band": "G",
            "dist_ly": None,
            "links": {},
        }
    ]
    out = tmp_path / "o.png"
    render_png(m, img, out)
    a = np.asarray(Image.open(out).convert("RGB"), dtype=int)

    def green_pixels(cy):
        win = a[max(0, cy - 7) : cy + 8, 30:52]
        return int(((win[:, :, 1] > 140) & (win[:, :, 0] < 140)).sum())

    assert green_pixels((H - 1) - 20) > 0  # circle drawn at the flipped row
    assert green_pixels(20) == 0  # nothing at the unflipped row


def test_dso_redshift_distance_offline(monkeypatch, tmp_path):
    import uranometria.annotate.model as model

    monkeypatch.setattr(model, "solve", lambda image, **kw: dict(M51_SOLUTION))
    monkeypatch.setattr(model, "_image_size", lambda image: (3872, 2192))
    m = model.build_model(tmp_path / "f.fit", allow_online=False)
    m51 = next(o for o in m["objects"] if o["designation"] == "M51")
    # Hubble-flow from OpenNGC redshift: ~22 Mly for M51
    assert 15e6 < m51["dist_ly"] < 32e6


def test_dso_distances_merge_and_failure(monkeypatch, tmp_path):
    import uranometria.annotate.model as model

    monkeypatch.setattr(model, "solve", lambda image, **kw: dict(M51_SOLUTION))
    monkeypatch.setattr(model, "_image_size", lambda image: (3872, 2192))
    monkeypatch.setattr(model, "named_bright_stars", lambda *a, **k: [])
    monkeypatch.setattr(model, "stars_in_field", lambda *a, **k: [])
    monkeypatch.setattr(model, "dso_distances", lambda desigs: {"IC 4277": 500_000_000})
    m = model.build_model(tmp_path / "f.fit", allow_online=True)
    ic = next(o for o in m["objects"] if o["designation"] == "IC 4277")
    assert ic["dist_ly"] == 500_000_000  # SIMBAD fill for redshift-less DSOs

    def boom(desigs):
        raise RuntimeError("simbad down")

    monkeypatch.setattr(model, "dso_distances", boom)
    m = model.build_model(tmp_path / "f.fit", allow_online=True)
    assert any("distance lookup failed" in w for w in m["warnings"])


def test_star_dist_ly_passthrough(monkeypatch, tmp_path):
    import uranometria.annotate.model as model

    monkeypatch.setattr(model, "solve", lambda image, **kw: dict(M51_SOLUTION))
    monkeypatch.setattr(model, "_image_size", lambda image: (3872, 2192))
    monkeypatch.setattr(model, "dso_distances", lambda desigs: {})
    monkeypatch.setattr(model, "named_bright_stars", lambda *a, **k: [])
    monkeypatch.setattr(
        model,
        "stars_in_field",
        lambda *a, **k: [
            {
                "designation": "TYC 1-1-1",
                "ra": 202.7,
                "dec": 47.1,
                "mag": 10.9,
                "band": "G",
                "dist_ly": 3196,
            }
        ],
    )
    m = model.build_model(tmp_path / "f.fit", allow_online=True)
    star = next(o for o in m["objects"] if o["kind"] == "star")
    assert star["dist_ly"] == 3196


def test_place_label_never_flips_anchor():
    """The strike-through invariant: anchor side always matches the leader
    direction, even for objects hard against the frame edges."""
    from uranometria.annotate.render_png import _place_label

    W, H = 1000, 800

    def no_crossings(*a):
        return 0

    for x, y in [(950, 400), (990, 100), (30, 400), (500, 30), (500, 770), (950, 770)]:
        lx, ly, ha = _place_label(x, y, W, H, W / 2, H / 2, [], no_crossings)
        assert (lx >= x) == (ha == "left"), (x, y, lx, ha)
        assert 0.02 * W <= lx <= 0.98 * W


# ---- standalone HTML page (uranometria-3) -----------------------------------


def test_render_html_standalone(tmp_path):
    from PIL import Image

    from uranometria.annotate.render_html import render_html

    img = tmp_path / "tiny.jpg"
    Image.new("RGB", (80, 60), (5, 5, 20)).save(img)
    m = _tiny_model()
    m["solved"]["pixel_frame"] = "raster0"
    m["objects"][0]["aliases"] = ["NGC 5194"]
    m["objects"][0]["dist_ly"] = 22_000_000
    m["objects"][0]["links"] = {"simbad": "https://simbad/x", "wikipedia": "https://wiki/x"}
    out = tmp_path / "page.html"
    render_html(m, img, out)
    page = out.read_text()
    assert "data:image/jpeg;base64," in page  # image embedded, self-contained
    assert "attachPanZoom" in page
    assert 'id="annotations"' in page  # ANNOTATIONS toggle (overlay + panel)
    assert "buildAnnotationUI" in page  # shared viewer builds cards client-side
    assert 'id="ann-model"' in page  # model embedded as JSON
    assert "NGC 5194" in page  # aliases carried in the model
    assert "22000000" in page  # distance carried in the model
    assert "https://simbad/x" in page and "wikipedia" in page
    assert 'id="search"' in page


def test_render_html_tiff_reencoded_for_browser(tmp_path):
    from PIL import Image

    from uranometria.annotate.render_html import render_html

    img = tmp_path / "stack.tif"
    Image.new("RGB", (80, 60), (200, 10, 10)).save(img)
    m = _tiny_model()
    m["solved"]["pixel_frame"] = "raster0"
    out = tmp_path / "page.html"
    render_html(m, img, out)
    page = out.read_text()
    assert "data:image/jpeg;base64," in page  # re-encoded, browsers can't do TIFF
    assert "data:image/tiff" not in page


def test_render_html_rejects_nonfinite_label_scale(tmp_path):
    import pytest
    from PIL import Image

    from uranometria.annotate.render_html import render_html

    img = tmp_path / "tiny.jpg"
    Image.new("RGB", (80, 60)).save(img)
    m = _tiny_model()
    m["solved"]["pixel_frame"] = "raster0"
    with pytest.raises(ValueError, match="finite"):
        render_html(m, img, tmp_path / "p.html", label_scale=float("nan"))


def test_render_html_rejects_nonfinite_model_values(tmp_path):
    import pytest
    from PIL import Image

    from uranometria.annotate.render_html import render_html

    img = tmp_path / "tiny.jpg"
    Image.new("RGB", (80, 60)).save(img)
    m = _tiny_model()
    m["solved"]["pixel_frame"] = "raster0"
    m["objects"][0]["x"] = float("nan")
    with pytest.raises(ValueError):  # allow_nan=False refuses the embed
        render_html(m, img, tmp_path / "p.html")


def test_render_html_rejects_mismatched_image(tmp_path):
    import pytest
    from PIL import Image

    from uranometria.annotate.render_html import render_html

    img = tmp_path / "wrong.jpg"
    Image.new("RGB", (100, 60)).save(img)  # model says 80x60
    m = _tiny_model()
    m["solved"]["pixel_frame"] = "raster0"
    with pytest.raises(ValueError, match="model was built for"):
        render_html(m, img, tmp_path / "page.html")


def test_render_html_cross_frame_flip(tmp_path):
    from PIL import Image

    from uranometria.annotate.render_html import render_html

    img = tmp_path / "tiny.jpg"
    Image.new("RGB", (80, 60)).save(img)
    m = _tiny_model()  # pixel_frame stays fits0: jpg display must flip y
    out = tmp_path / "page.html"
    render_html(m, img, out)
    page = out.read_text()
    assert '"y": 34.0' in page  # (60-1) - 25
    assert '"y": 25.0' not in page


def test_render_html_escapes_all_angle_brackets(tmp_path):
    from PIL import Image

    from uranometria.annotate.render_html import render_html

    img = tmp_path / "tiny.jpg"
    Image.new("RGB", (80, 60)).save(img)
    m = _tiny_model()
    m["solved"]["pixel_frame"] = "raster0"
    m["objects"][0]["name"] = "<!--<script>evil"
    out = tmp_path / "page.html"
    render_html(m, img, out)
    page = out.read_text()
    start = page.index('id="ann-model">') + len('id="ann-model">')
    payload = page[start : page.index("</script>", start)]
    assert "<" not in payload  # every < is backslash-u003c escaped
    assert r"\u003c!--\u003cscript" in payload


def test_render_html_coerces_model_strings(tmp_path):
    from PIL import Image

    from uranometria.annotate.render_html import render_html

    img = tmp_path / "tiny.jpg"
    Image.new("RGB", (80, 60)).save(img)
    m = _tiny_model()
    m["solved"]["pixel_frame"] = "raster0"
    m["image_size"] = ["80", "60"]  # hand-edited model: strings, not ints
    out = tmp_path / "page.html"
    render_html(m, img, out, label_scale="2")
    page = out.read_text()
    assert 'viewBox="0 0 80 60"' in page
    assert "labelScale: 2.0" in page


def test_cli_render_html_size_mismatch_clean_error(tmp_path):
    import json

    from click.testing import CliRunner
    from PIL import Image

    from uranometria.cli import main

    img = tmp_path / "wrong.jpg"
    Image.new("RGB", (100, 60)).save(img)
    m = _tiny_model()
    m["solved"]["pixel_frame"] = "raster0"
    mp = tmp_path / "m.json"
    mp.write_text(json.dumps(m))
    result = CliRunner().invoke(main, ["render", str(mp), str(img), "--html"])
    assert result.exit_code != 0
    assert "model was built for" in result.output  # ClickException, not traceback


def test_render_html_fits_source_flips_nothing(tmp_path):
    import numpy as np
    from astropy.io import fits

    from uranometria.annotate.render_html import render_html

    data = (np.ones((3, 60, 80)) * 500).astype("float32")
    f = tmp_path / "t.fit"
    fits.PrimaryHDU(data).writeto(f)
    m = _tiny_model()
    m["image"] = "t.fit"  # fits0 model + fits render: direct coordinates
    out = tmp_path / "page.html"
    render_html(m, f, out)
    page = out.read_text()
    assert '"y": 25.0' in page  # M51 y unchanged in the embedded model
    assert "data:image/jpeg;base64," in page  # stretched render embedded


def test_cli_render_html(tmp_path):
    import json

    from click.testing import CliRunner
    from PIL import Image

    from uranometria.cli import main

    img = tmp_path / "tiny.jpg"
    Image.new("RGB", (80, 60)).save(img)
    m = _tiny_model()
    m["solved"]["pixel_frame"] = "raster0"
    mp = tmp_path / "m.json"
    mp.write_text(json.dumps(m))
    result = CliRunner().invoke(main, ["render", str(mp), str(img), "--html"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "tiny_annotated.html").is_file()


def test_cluster_nebula_distance_harmonized(monkeypatch, tmp_path):
    """Sh2-142 and NGC 7380 are one complex: the nebula inherits the
    cluster's (better-measured) distance instead of a contradictory one."""
    import uranometria.annotate.model as model

    monkeypatch.setattr(model, "solve", lambda image, **kw: dict(M51_SOLUTION))
    monkeypatch.setattr(model, "_image_size", lambda image: (3872, 2192))
    monkeypatch.setattr(model, "named_bright_stars", lambda *a, **k: [])
    monkeypatch.setattr(model, "stars_in_field", lambda *a, **k: [])

    def fake_dsos(*a, **k):
        return [
            {
                "disp": "NGC 7380",
                "common": "",
                "type": "Cluster + nebula",
                "constellation": "Cepheus",
                "ra": 202.5,
                "dec": 47.2,
                "z": None,
                "aliases": [],
                "sep_deg": 0.0,
            },
            {
                "disp": "Sh2-142",
                "common": "",
                "type": "Emission nebula (H II)",
                "constellation": "",
                "ra": 202.55,
                "dec": 47.25,
                "z": None,
                "aliases": [],
                "sep_deg": 0.05,
            },
        ]

    monkeypatch.setattr(model, "dsos_in_field", fake_dsos)
    monkeypatch.setattr(model, "dso_distances", lambda d: {"NGC 7380": 7247, "Sh2-142": 11350})
    m = model.build_model(tmp_path / "f.fit", allow_online=True)
    dso = {o["designation"]: o for o in m["objects"] if o["kind"] == "dso"}
    assert dso["NGC 7380"]["dist_ly"] == 7247
    assert dso["Sh2-142"]["dist_ly"] == 7247  # inherited from the cluster


def test_fmt_dist_ly_approx():
    from uranometria.annotate.render_png import fmt_dist_ly

    assert fmt_dist_ly(7247, approx=True) == "~7,200 ly"
    assert fmt_dist_ly(7247) == "7,247 ly"
    assert fmt_dist_ly(365) == "365 ly"
    assert fmt_dist_ly(22_000_000, approx=True) == "~22 Mly"


def test_render_html_viewport_filter(tmp_path):
    from PIL import Image

    from uranometria.annotate.render_html import render_html

    img = tmp_path / "tiny.jpg"
    Image.new("RGB", (80, 60)).save(img)
    m = _tiny_model()
    m["solved"]["pixel_frame"] = "raster0"
    out = tmp_path / "page.html"
    render_html(m, img, out)
    page = out.read_text()
    assert "function inView(" in page  # zoom filters the sidebar
    assert "IN VIEW" in page
    assert "attachPanZoom(svg, 80, 60, applyFilter)" in page


def test_html_label_scale(tmp_path):
    from PIL import Image

    from uranometria.annotate.render_html import render_html

    img = tmp_path / "big.jpg"
    Image.new("RGB", (2000, 1000)).save(img)
    m = _tiny_model(2000, 1000)
    m["solved"]["pixel_frame"] = "raster0"
    for o in m["objects"]:
        o["x"], o["y"] = 100.0, 100.0
    out = tmp_path / "p.html"
    render_html(m, img, out)
    assert "labelScale: 1.0" in out.read_text()  # builder sizes labels from this
    render_html(m, img, out, label_scale=2.0)
    assert "labelScale: 2.0" in out.read_text()


def test_chart_annotation_label_scale(tmp_path):
    import uranometria

    (tmp_path / "pic.jpg").write_bytes(b"x")
    cfg = {"objects": [{"id": "M31", "image": "pic.jpg"}], "annotation_label_scale": 1.5}
    out = tmp_path / "map.html"
    uranometria.generate(cfg, out, allow_online=False)
    assert "const ANN_LABEL_SCALE = 1.5;" in out.read_text()


def _fake_simbad_module(rows, ids_by_designation=None, captured=None):
    """A stand-in astroquery.simbad module: enough surface for
    named_bright_stars without network or astroquery installed."""
    import sys
    import types

    class FakeTable:
        def __init__(self, colnames, data):
            self.colnames = colnames
            self._data = data

        def __iter__(self):
            return iter(self._data)

        def __len__(self):
            return len(self._data)

    class FakeSimbad:
        def add_votable_fields(self, *fields):
            if captured is not None:
                captured["fields"] = fields

        def query_region(self, center, radius, criteria):
            if captured is not None:
                captured["criteria"] = criteria
            cols = ["main_id", "ra", "dec", "V", "sp_type", "plx_value", "otype", "nbref"]
            return FakeTable(cols, rows)

        def query_objectids(self, designation):
            if captured is not None:
                captured.setdefault("objectid_calls", []).append(designation)
            ids = (ids_by_designation or {}).get(designation)
            if ids is None:
                raise RuntimeError("no ids")
            return FakeTable(["ID"], [{"ID": i} for i in ids])

    mod = types.ModuleType("astroquery.simbad")
    mod.Simbad = FakeSimbad
    pkg = types.ModuleType("astroquery")
    pkg.simbad = mod
    return pkg, mod


def test_named_bright_stars_notable_gate(monkeypatch):
    from uranometria.annotate.field import named_bright_stars

    rows = [
        # famous but below the brightness bar: must be labeled, by its NAME alias
        {
            "main_id": "HD 226868",
            "ra": 299.59,
            "dec": 35.2,
            "V": 8.91,
            "sp_type": "O9.7Iabpvar",
            "plx_value": 0.55,
            "otype": "HXB",
            "nbref": 4634,
        },
        # ordinary star just below the bar: stays anonymous
        {
            "main_id": "HD 999999",
            "ra": 299.6,
            "dec": 35.3,
            "V": 9.0,
            "sp_type": "G2",
            "plx_value": None,
            "otype": "*",
            "nbref": 20,
        },
        # bright star: passes on magnitude alone, not notable
        {
            "main_id": "HD 227018",
            "ra": 299.98,
            "dec": 35.3,
            "V": 7.5,
            "sp_type": "O6.5",
            "plx_value": None,
            "otype": "*",
            "nbref": 150,
        },
        # famous with no optical magnitude: never labeled onto blank sky
        {
            "main_id": "PSR J0000+0000",
            "ra": 299.7,
            "dec": 35.1,
            "V": None,
            "sp_type": None,
            "plx_value": None,
            "otype": "Psr",
            "nbref": 3000,
        },
    ]
    captured = {}
    pkg, mod = _fake_simbad_module(
        rows,
        ids_by_designation={"HD 226868": ["HD 226868", "X Cyg X-1", "TYC 2678-791-1"]},
        captured=captured,
    )
    monkeypatch.setitem(__import__("sys").modules, "astroquery", pkg)
    monkeypatch.setitem(__import__("sys").modules, "astroquery.simbad", mod)

    out = named_bright_stars(299.8, 35.2, 1.0)
    assert "nbref" in captured["fields"]
    assert "nbref >= 300" in captured["criteria"]
    got = {s["designation"]: s for s in out}
    assert set(got) == {"Cyg X-1", "HD 227018"}
    assert got["Cyg X-1"]["notable"] is True and got["Cyg X-1"]["mag"] == 8.91
    assert got["HD 227018"]["notable"] is False
    assert "_nbref" not in got["Cyg X-1"]
    # only notables cost an alias lookup
    assert captured["objectid_calls"] == ["HD 226868"]

    # fame must never gate STRICTER than brightness: with the field-star
    # limit tightened below the bright bar, notables face max(8.5, 6.0)=8.5,
    # the same bar an ordinary star faces — so V 8.91 drops on equal terms
    # instead of being singled out by the tighter faint limit.
    out = named_bright_stars(299.8, 35.2, 1.0, notable_faint_limit=6.0)
    assert [s["designation"] for s in out] == ["HD 227018"]

    # notable_refs=0 restores the pure brightness gate
    out = named_bright_stars(299.8, 35.2, 1.0, notable_refs=0)
    assert "nbref" not in captured["criteria"]
    assert [s["designation"] for s in out] == ["HD 227018"]


def test_famous_alias_fallbacks(monkeypatch):
    from uranometria.annotate.field import _famous_alias

    pkg, mod = _fake_simbad_module(
        [],
        ids_by_designation={
            "A": ["HD 1", "Cyg X-3"],
            "B": ["HD 2", "TYC 1-2-3"],
            "C": ["HD 3", "X Sco X-1", "NAME  Antares B"],
        },
    )
    sim = mod.Simbad()
    # X-source style beats main_id when there is no NAME alias
    assert _famous_alias(sim, "A") == "Cyg X-3"
    # a NAME alias beats everything, stripped of prefix and padding
    assert _famous_alias(sim, "C") == "Antares B"
    # nothing famous in the list: keep what we had
    assert _famous_alias(sim, "B") == "B"
    # ids lookup failing keeps what we had
    assert _famous_alias(sim, "unknown") == "unknown"


def test_model_passes_notable_flag(monkeypatch, tmp_path):
    import uranometria.annotate.model as model

    named = [
        {
            "designation": "Cyg X-1",
            "notable": True,
            "ra": 202.86,
            "dec": 47.27,
            "mag": 8.91,
            "band": "V",
            "sp_type": "O9.7Iabpvar",
            "dist_ly": 7100,
        }
    ]
    monkeypatch.setattr(model, "solve", lambda image, **kw: dict(M51_SOLUTION))
    monkeypatch.setattr(model, "_image_size", lambda image: (3872, 2192))
    seen = {}
    monkeypatch.setattr(model, "named_bright_stars", lambda *a, **k: (seen.update(k), named)[1])
    monkeypatch.setattr(model, "stars_in_field", lambda *a, **k: [])
    m = model.build_model(tmp_path / "f.fit", allow_online=True, notable_refs=500)
    star = [o for o in m["objects"] if o["kind"] == "star"][0]
    assert star["named"] is True and star["notable"] is True
    assert star["designation"] == "Cyg X-1"
    # build_model forwards the fame knob and ties the notable faint limit
    # to the field-star mag limit
    assert seen == {"notable_refs": 500, "notable_faint_limit": 12.5}


def test_alias_lookup_cap(monkeypatch):
    import uranometria.annotate.field as field

    rows = [
        {
            "main_id": f"HD {i}",
            "ra": 299.0 + i * 0.01,
            "dec": 35.0,
            "V": 8.9,
            "sp_type": None,
            "plx_value": None,
            "otype": "HXB",
            "nbref": refs,
        }
        for i, refs in enumerate([1000, 500, 400])
    ]
    captured = {}
    pkg, mod = _fake_simbad_module(
        rows,
        ids_by_designation={f"HD {i}": [f"HD {i}", f"NAME Famous {i}"] for i in range(3)},
        captured=captured,
    )
    monkeypatch.setitem(__import__("sys").modules, "astroquery", pkg)
    monkeypatch.setitem(__import__("sys").modules, "astroquery.simbad", mod)
    monkeypatch.setattr(field, "MAX_ALIAS_LOOKUPS", 2)

    out = field.named_bright_stars(299.0, 35.0, 1.0)
    # most-cited two get the round trips, in nbref order; the third keeps main_id
    assert captured["objectid_calls"] == ["HD 0", "HD 1"]
    got = {s["designation"] for s in out}
    assert got == {"Famous 0", "Famous 1", "HD 2"}
    assert all(s["notable"] for s in out)
