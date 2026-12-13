# AGENTS.md: ha-avpro-edge

This project follows agentic SDLC v3.0 (`ajguerre1/agentic-sdlc`, `AGENTIC_SDLC.md`). That guide decides anything this file doesn't cover. Where this file is more specific, this file wins.

## Project

- **What it is:** a Home Assistant custom integration for the AVPro Edge AUHD-series HDMI matrix (AC-MX44-AUHD), over its telnet command set with the HTTP (CGI) interface as fallback and supplement, installed through HACS. Domain `ha_avpro_edge`, package `custom_components/ha_avpro_edge/`; the protocol client is in `avpro/`. What users see is in `README.md`, developer setup in `CONTRIBUTING.md`.
- **Stack:** Python 3.14; Home Assistant 2026.8.0 or later (`hacs.json`); ruff, targeting `py313`; pytest with `pytest-asyncio`, `pytest-cov` and `pytest-homeassistant-custom-component`; hassfest and the HACS action in CI.
- **Modules:** E (releases, `docs/agentic-sdlc/RELEASES.md`) and P (public repo).
- **Live systems:** the AV matrix, on the LAN, reached over HTTP and telnet; the integration switches its routing and settings. Agents may read it over HTTP only, and what it returns is site data. A telnet connection, which every probe in `scripts/` opens, takes its one client slot, which Home Assistant holds, and port 23 then refuses connections for about 60 s, so a probe, even a read-only one, waits for Alvaro's yes like a write. Any write (a route, a setting, `send_command`, `probe_lcd_keylock.py`) waits for Alvaro's yes to that write in the session; afterwards, put back what you found (guide §7). Tests use `tools/fake_avpro.py`, a fake matrix with fault injection (`--list-faults`), and the fakes in `tests/`.

## Checks (run before every PR; CI's `gate` runs the same)

```text
pip install ruff pytest pytest-asyncio pytest-cov aiohttp
python -P -m pytest -c pyproject.toml --import-mode=importlib -p no:cacheprovider tests/test_no_site_data.py
python -P -m pytest -c pyproject.toml --import-mode=importlib -p no:cacheprovider tests/test_transport_discipline.py
ruff check .
ruff format --check .
pytest tests/ --ignore=tests/ha
```

The two guards run first, each in a process of its own, so no other file in the repo runs alongside them, and every file those processes load is in CODEOWNERS (guide §3). `-P` and `--import-mode=importlib` keep the repo root off `sys.path`, so a new file there can't load into a guard's process, and `-c pyproject.toml` keeps a new `pytest.ini`, `tox.ini` or `setup.cfg` from changing their options. CI and `.githooks/pre-push` run them the same way before the full suite. The hook refuses the push, and never skips, when the guards can't run (no `.venv` in this checkout or the main checkout whose Python has pytest, pytest-asyncio, aiohttp and ruff) or when the site-data guard says it is INACTIVE (no `local/site-terms.txt` here or in the main checkout): CI has no denylist, so the hook is the only place the named-terms check runs. `tests/ha/` imports Home Assistant, which can't be imported on Windows, so it runs in CI only (`pip install -r requirements-test.txt`, then `pytest tests/ --cov=custom_components/ha_avpro_edge --cov-fail-under=95`). Coverage under 95%, the quality scale's Silver bar, fails CI. CI also checks that `strings.json` and `translations/en.json` are identical, and runs hassfest and HACS validation. `ruff check` and `ruff format --check` are separate checks; run both.

## Lanes

- **Critical** paths are the ones in `.github/CODEOWNERS`: GitHub waits for Alvaro's approval before merging.
- **Routine** is everything else: it merges when CI passes.
- **The agent rule.** Code that acts on a live system, moves money, handles credentials, deletes data or deploys goes under a critical path. Otherwise, add its path to CODEOWNERS in the same PR.

This project's critical paths:
- `avpro/`: the HTTP and telnet transports, the protocol, the models and the HTTP supplement build and send every command the matrix receives. New code that writes to the matrix goes there too.
- `coordinator.py`, `media_player.py`, `select.py`, `switch.py` and `button.py`: they route outputs, switch streams and settings, and reset an input's hot plug. `entity.py`: it keeps the key each writing entity passes, through the coordinator, to `transport.async_command`. `services.py` and `services.yaml`: `route_all`, and `send_command`'s raw commands and the endpoints it may reach.
- `config_flow.py`, `const.py` and `__init__.py`: the `allow_writes` option, its default, and where it reaches the client and the transport. `transport_select.py`: which wire the integration takes, and its telnet probe.
- `scripts/`: every probe opens telnet to a real matrix, and `probe_lcd_keylock.py` writes to it.
- The guards: `.gitignore` and `tests/test_no_site_data.py` keep site data out of this public repo, and `tests/test_transport_discipline.py` keeps anything from opening port 23 under the `http` setting. Its behavioural half (T-X1 to T-X3) is `tests/ha/test_transport_selection.py`, which it checks for. `tests/__init__.py` loads in each guard's process, with `tests/conftest.py` and `avpro/`.
- `manifest.json` and `hacs.json`: they set the integration's dependencies, its version, and the Home Assistant version it needs.

## Workflow (guide §4)

1. Use one branch and one Orca worktree per task.
2. Write the code and its tests, then run the checks above.
3. Open the PR, using Conventional Commits, with `Closes #n`, the lane and the check output.
4. Run one fix round: fix or answer every review thread, and resolve it. Anything for later becomes an issue labelled `follow-up`.
5. Run `gh pr merge --auto --squash`. If `main` moves on, run `gh pr update-branch`.
6. Clean up once the PR is merged or closed: the branch, the worktree and the scratch (guide §5).

## Never

- Merge by hand, approve a PR, or use admin bypass.
- Force-push, rewrite published history, or delete `main`, `state` or a tag.
- Create a release tag or deploy, except through the release gate with a code Alvaro has just given.
- Act on a live system (guide §7), apart from what **Live systems** allows on the matrix: reads over HTTP, and a write only after Alvaro's yes to that write in the session, then restored. Never its network settings or factory reset.
- Read, print or commit credentials.
- Get around a refusal. Say what was refused, and ask.

## Project notes

- **The matrix is live and routes every display in the house.** Any write changes what someone is watching: a route, an output's stream switch, an EDID change or a hot plug reset can blank a screen. So each write waits for Alvaro's yes to it in the session, one class of write per run: record what you found first, and restore it afterwards.
- **A `send_command` reply is an echo, not a read-back.** The matrix can answer `ok` with the new value and never apply it. One such EDID write blanked a television and left no trace in the device state, the signal readings or Home Assistant. Confirm on the control or the matrix's own web page, and send one only when someone can see the screens it might affect.
- **Never reach network settings or factory reset.** The integration blocks both on purpose (`send_command` can't select them); keep it that way.
- **One telnet client, and Home Assistant holds it.** A second connection is refused, not timed out. Taking the slot pushes the integration onto its HTTP fallback and raises a repair issue, and after any disconnect port 23 refuses connections for about 60 s. That's why agents read the matrix over HTTP only.
- **Public repo, no site data.** Port names are room and source names on a real installation. No real IPs, MACs, hostnames, or port, source or room names in code, tests, fixtures, docs, commit messages or issues. Tests use invented values and name entities by index. `tests/test_no_site_data.py` checks every file for addresses and MACs, and for the terms in the gitignored `local/` denylist, where the real values live; from a worktree it reads the main checkout's, and with none it skips and says the guard is INACTIVE, which `.githooks/pre-push` refuses. Raw probe output goes to the gitignored `scripts/output/`.
- **Nothing under `avpro/` imports Home Assistant.** A test enforces it; it keeps the protocol tests runnable on Windows.
- **Enforced by tests:** a constant carries the measurement behind it, or says it couldn't be measured; a value the hardware never reported reads as unknown, never as a plausible default; every fake fault is asserted and every defence has a fault behind it; every non-`done` rule in `quality_scale.yaml` has a reason; every scenario in `docs/testing/` is implemented or deferred with a reason.
- **Where the bugs live.** The first live pass found five defects while the suite was green, three on paths that only run after something else failed: error handling, reconnect, and availability during an outage. When you touch the transport, the coordinator or an entity's change gate, drive a real outage through one entity per platform. A hardware surprise becomes a fault in `tools/fake_avpro.py`. The record, with what's still open: `docs/deployment/live-verification-checklist.md`.
- **Python 3.14 in CI, `py313` for ruff.** Home Assistant 2026.3 and later need Python 3.14.2; on 3.13, pip quietly resolved Home Assistant 2026.2.3, below `hacs.json`'s 2026.8.0, so `requirements-test.txt` sets a floor on `pytest-homeassistant-custom-component` and says why. Ruff's `target-version` in `pyproject.toml` stays `py313` on purpose; don't change it.
- **The weekly run can stop.** GitHub turns off a public repo's scheduled workflows after 60 days without activity, as it did to the old `validate.yml` in November 2026. When `weekly.yml` shows as disabled, turn it back on with `gh workflow enable weekly.yml`.
- **Credentials.** The matrix needs none. Home Assistant access, when a task needs it, goes through the machine-wide store, as Alvaro's global `CLAUDE.md` says: load it, never read it.
