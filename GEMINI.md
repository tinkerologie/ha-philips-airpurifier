# Gemini Instructions

This repository uses a shared AI agent instruction system. **All instructions are in [`AGENTS.md`](AGENTS.md).**

Read `AGENTS.md` completely before starting any work.

## Quick Reference

- **Domain:** `philips_airpurifier`
- **Title:** Philips AirPurifier
- **Class prefix:** `PhilipsAirPurifier`
- **Main code:** `custom_components/philips_airpurifier/`
- **Validate:** `./script/check` (type-check + lint + spell)
- **Test:** `./script/test --cov` (`--no-cov` for single-file runs), `./script/test-minimum`
- **Run HA:** `./script/develop`

## Path-Specific Instructions

Consult `.github/instructions/*.instructions.md` when working on specific areas:

- `python.instructions.md` — Python style, async patterns, HA imports
- `entities.instructions.md` — Entity platform patterns, inheritance
- `config_flow.instructions.md` — Config flow, discovery, reconfigure
- `coordinator.instructions.md` — DataUpdateCoordinator patterns
- `api.instructions.md` — API client, exception hierarchy
- `services_yaml.instructions.md` — Service action definitions
- `translations.instructions.md` — Translation file structure
- `tests.instructions.md` — Testing patterns and fixtures
