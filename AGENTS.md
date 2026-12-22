# AI Agent Instructions

## Mandatory Development Workflow for AI Agents

All AI coding assistants MUST follow this workflow on `tinkerologie/ha-philips-airpurifier`:

1. **Issue-First:** Never start writing code or opening a PR without an existing GitHub Issue (maintainers may use `None` in Related Issues for housekeeping/releases only).
2. **Issue Template:** Create issues using `.github/ISSUE_TEMPLATE/01-bug-report.yml` (bugs) or `02-enhancement-request.yml` (enhancements).
3. **Branch Discipline:** Work on a dedicated branch (`feat/<issue-id>-<description>` or `fix/<issue-id>-<description>`). Never commit directly to `main`, and never push manual commits onto `dependabot/*` branches (breaks Dependabot signature verification; use `@dependabot recreate` or open a superseding PR).
4. **Changelog:** Update `CHANGELOG.md` under `## [Unreleased]` for user-facing, architectural, or workflow changes.
5. **Local Verification:** Run `./script/check`, `./script/ha-version-sync`, `./script/test --cov`, and `./script/test-minimum` locally before committing. All tests must pass at **100% coverage** (`fail_under = 100`) with zero errors.
6. **PR Template:** Use `.github/PULL_REQUEST_TEMPLATE.md`. Complete all fields, link the issue (`Closes #<id>` / `Fixes #<id>` / `Part of #<id>`), check every Pre-Submission Governance box, and paste real local terminal output.
7. **Draft PR First:** Open PRs as draft (`gh pr create --draft`).
8. **CI Verification:** Wait for all CI checks to pass on the draft PR.
9. **Ready for Review:** Mark ready (`gh pr ready`) once draft CI is green.
10. **Review Clearance:** Resolve all review comments, verify **Greptile Confidence Score: 5/5** on the current HEAD commit, and verify Codecov reports zero errors/warnings and no coverage drop before merging.

## Project Identity & Architecture

- **Domain:** `philips_airpurifier` (`DOMAIN` in `const.py`)
- **Title:** Philips AirPurifier (`manifest.json`)
- **Class prefix:** `PhilipsAirPurifier`
- **Minimum HA:** `2026.12.0` (Python 3.14.2+, managed with `uv`)
- **Communication:** Local push over CoAP via `philips-airctrl` (`CoAPClient.observe_status()` + watchdog).
- **Config entry data:** Stored on `entry.runtime_data` (`PhilipsAirPurifierConfigEntry`). Never use `hass.data[DOMAIN]`.
- **Device models:** Data-driven in `device_models.py` (`DEVICE_MODELS` → `DeviceModelConfig` in `model.py`) across 3 API generations (Gen1: `pwr`/`om`, Gen2: `D01-XX`/`D03-XX`, Gen3: `D01SXX`/`D03XXX`). Add or change models in data, not subclasses.

**Flat module layout** (`custom_components/philips_airpurifier/`) — place new code in the matching module; do not add new packages or top-level modules without explicit approval:

- `client.py` — CoAP client wrapper and nudge helpers
- `coordinator.py` — DataUpdateCoordinator, observe loop, watchdog, reconnect
- `config_flow.py` — User, DHCP discovery, reconfigure, and options flows
- `entity.py` — Base entity class (`PhilipsAirPurifierEntity`)
- `model.py`, `device_models.py` — `DeviceModelConfig` and `DEVICE_MODELS`
- `<platform>.py` — Entity platforms (`fan`, `sensor`, `switch`, `light`, `select`, `number`, `climate`, `humidifier`, `binary_sensor`, `event`)
- `services.py`, `services.yaml` — Service actions (registered in `async_setup()`, never `async_setup_entry()`)
- `diagnostics.py`, `repairs.py`, `frontend.py`, `helpers.py`

## Validation & Local Scripts

Always use the repository scripts rather than raw `hass` or `pytest` commands:

- `./script/setup/bootstrap` — Create `.local/ha-venv` (symlinked at `.venv`), run `uv sync --all-extras`, `npm ci`, and `pre-commit install`
- `./script/check` — Full static validation (`type-check` + `lint-check` + `spell-check` + local `hassfest`)
- `./script/type-check` / `./script/python-check` / `./script/yaml-check` / `./script/shell-check` / `./script/spell-check` / `./script/ha-version-sync`
- `./script/test --cov` — Full test suite with 100% coverage enforcement (use `./script/test tests/test_<mod>.py --no-cov` for single-file runs; passing `--cov=<mod>` pre-imports the module before HA fixtures initialize)
- `./script/test-minimum` — Full test suite on the minimum supported HA version (`2026.12.0`)
- `./script/develop` — Run local Home Assistant instance (logs in `config/home-assistant.log`)
- Optional local deployment config (if present, gitignored): `.local/deploy.env`

## Detailed Standards (Context Pointers)

Consult the matching instruction file in `.github/instructions/` before editing that area:

- **Python / async / typing / error handling:** `.github/instructions/python.instructions.md`
- **Entities & platforms:** `.github/instructions/entities.instructions.md`
- **Coordinator & API client:** `.github/instructions/coordinator.instructions.md`, `.github/instructions/api.instructions.md`
- **Config / discovery / reconfigure flows:** `.github/instructions/config_flow.instructions.md`
- **Service actions & YAML:** `.github/instructions/service_actions.instructions.md`, `.github/instructions/services_yaml.instructions.md`, `.github/instructions/yaml.instructions.md`
- **Manifest, JSON, translations, repairs:** `.github/instructions/manifest.instructions.md`, `.github/instructions/json.instructions.md`, `.github/instructions/translations.instructions.md`, `.github/instructions/repairs.instructions.md`
- **Tests & fixtures:** `.github/instructions/tests.instructions.md`

## Boundaries & Conventions

- **Breaking changes:** Warn explicitly before altering entity IDs, unique IDs, config entry schemas, state/attribute formats, service signatures, or config options.
- **Translations:** Update `strings.json` and `translations/en.json` when adding user-facing strings; never machine-translate other locale files without asking.
- **Documentation:** Never drop ad-hoc `.md` files into code directories or `.github/`; put scratch notes in `.ai-scratch/` (gitignored).
- **Commits:** Follow Conventional Commits (`feat:`, `fix:`, `chore:`, `refactor:`, `docs:`, `ci:`).
- **Entry points:** `CLAUDE.md` and `GEMINI.md` point here; `.github/copilot-instructions.md` is the compact Copilot summary.
