# External Policy Lock (Strictly Blind)

- Locked UTC: `2026-12-23T07:49:21.764289+00:00`
- **Zero-PR-Contact Attestation**: Derived strictly from default-branch (`main`) repository layout and CI configuration files. Zero PR pages, diffs, titles, comments, or commit lists for the 10 sampled PRs were accessed.

## Locked Policy Files

| Repository | Policy File | Obligations | SHA-256 | Public Sources Consulted (`main`) |
| :--- | :--- | :---: | :--- | :--- |
| `pytest-dev/pytest` | [pytest.evidence-policy.json](./pytest.evidence-policy.json) | 4 | `156468f2c85a269f81937e4c27c319fbd2cab12baab19f6df3c5f2b068033e34` | `pyproject.toml`, `tox.ini`, workflow listing |
| `huggingface/huggingface_hub` | [huggingface_hub.evidence-policy.json](./huggingface_hub.evidence-policy.json) | 5 | `a973744659c3581913d5e82684664297a4427ade5ff31c49d1146c9ac354959f` | `pyproject.toml`, `.github/workflows/python-tests.yml`, `.github/workflows/python-quality.yml`, workflow listing |

## Caveats
- `pytest.evidence-policy.json` references `tox` environments (`py310`, `linting`) that require `tox` in the runner environment.
- `huggingface_hub.evidence-policy.json` references repo scripts (`utils/check_imports.py`, `utils/check_all_variable.py`, `utils/check_inference_input_params.py`, `utils/generate_cli_reference.py`) that expect the repo's corresponding venv/extras.
- Note on `huggingface_hub` CI: `python-tests.yml` ignores `docs/**`, so `HF_CLI_REFERENCE_SYNC` triggering on `docs/**` is an intentional testable contrast for the blind evaluation.
- Do NOT edit these two policy files until after `blind-ballot.csv` is finalized and hashed.
