# CLAUDE.md — postfx

Pure-Python, **CPU** image post-processing pipeline that gives images a
theme-based "look". No GPU, no ML. All code and docs are in English.

## Layout

| Path | Contents |
|------|----------|
| `postfx/color.py` | sRGB↔linear, Bradford white-balance matrices |
| `postfx/ops.py` | Atomic ops (pure functions) + `.cube` 3D LUT parse/apply |
| `postfx/pipeline.py` | Fixed processing order / orchestration |
| `postfx/theme.py` | YAML load, validation, DEFAULTS merge, categories |
| `postfx/condition.py` | YAML load/validation for condition profiles (grain/noise/halation multipliers) |
| `postfx/imgio.py` | Load/save (resolution preserved), deterministic seed |
| `postfx/sheet.py` | Contact-sheet (theme grid) generation |
| `postfx/cli.py` | `run` / `sheet` / `list` |
| `postfx/enums.py` | Typed `StrEnum` names: `Theme` / `Condition` / `Luts` (public API) |
| `postfx/themes/{grain,sensor,signature,experimental,luts}/` | Theme YAMLs + bundled `.cube` |
| `postfx/conditions/` | Condition YAMLs (`neutral` default + 5 shooting conditions) |
| `tests/` | pytest suite |

## Commands

Development and tests run in a throwaway container of uv's image with the repo
mounted at `/work`. The venv lives in the container (`UV_PROJECT_ENVIRONMENT`), so
nothing is installed or cached in the repo or on the host. pip is not used.
`requires-python` is `>=3.11`: Pillow 13.0.0, the first release without Pillow's
known vulnerabilities, needs 3.11.

```bash
docker run --rm -it -v "$PWD":/work -w /work \
  -e UV_PROJECT_ENVIRONMENT=/venv -e PYTHONDONTWRITEBYTECODE=1 \
  ghcr.io/astral-sh/uv:0.13.13-python3.14-trixie-slim bash
```

Inside it:

```bash
uv run --locked --extra dev pytest -q -p no:cacheprovider   # tests
uv audit --locked --preview-features audit-command           # known vulnerabilities in uv.lock (OSV; needs the network)
uv lock                        # after a dependency change; uv.lock is committed
uv run python -m postfx list   # themes (by category) + conditions
uv run python -m postfx run --input <file|folder> --theme <name> --condition <name> --out <dir>
uv run python -m postfx sheet --input <image> --out sheet.jpg
uv build                       # build wheel + sdist into dist/
```

The gate of a change is the tests, plus the audit whenever `uv.lock` changes. CI
(`.github/workflows/ci.yml`) runs both on every push to `main` and pull request.

## Invariants (do not break)

- **Processing order is fixed** (`pipeline.py`). Halation is in linear space, the
  LUT right after linear→sRGB, grain in sRGB. Don't reorder.
- **Every op is a pure function**: `(array, params) -> new array`, no side effects.
- **All intermediate work is float32 `[0,1]` RGB.** Convert to 8-bit only on save.
- **Resolution & aspect preserved** — no crop/resize (except the sheet preview).
- **Determinism**: grain seed from the filename hash (`imgio.seed_from_path`).
  Same image + theme = byte-identical output. Keep it.
- **Theme validation**: an unknown key raises; a missing key fills from `theme.DEFAULTS`.
- Keep the runtime deps minimal: `numpy, opencv-python-headless, Pillow, PyYAML`.

## Adding a theme / LUT

- Theme: add `postfx/themes/<category>/<name>.yaml` — the first comment lines are
  name / character / suited content; parameters follow (see `README.md`). No
  placeholder values — actually tune it. Verify with `sheet` + `pytest`.
- LUT: drop a `.cube` (3D) into `postfx/themes/luts/` + a YAML with
  `lut: { file: X.cube }`. See `postfx/themes/luts/README.md`.
- Condition: add `postfx/conditions/NN_<name>.yaml` with `grain` / `chroma_noise`
  / `halation` multipliers (an omitted key defaults to `1.0` = no scaling; an
  unknown key raises). The `NN_` prefix orders it by intensity. Keep `neutral`
  (all `1.0`) as the identity/default.
- After adding any theme / LUT / condition, add the matching member to
  `postfx/enums.py` (`Theme` / `Luts` / `Condition`). `tests/test_enums.py` fails
  if the enums drift from the shipped files.

## Release

Version is single-sourced from `postfx/__init__.py` (`__version__`). To publish:
bump it, update `CHANGELOG.md`, tag `vX.Y.Z`, and let the GitHub `publish`
workflow build + upload to PyPI (trusted publishing).
