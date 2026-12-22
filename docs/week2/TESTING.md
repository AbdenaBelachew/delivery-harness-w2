# Testing
```powershell
$env:PYTHONPATH = ".\src"
py -m pytest .\tests -q -p no:cacheprovider --basetemp=<a fresh directory outside the repo>
```
Collect only `tests/`. Do not collect `docker-backups/`, `.venv/`, generated product repositories, or runtime data directories.
(`--basetemp` avoids a Windows temp-symlink permission error seen on this machine.) Focused: test_factory_contract.py, test_world_contract.py, test_mcp_front_door.py, test_relay.py, test_pipeline.py, test_gateway_budget.py, test_compose.py, test_front_door.py, test_examiner.py, test_deployer.py, test_refund_desk.py. All use fakes or `httpx.MockTransport`; none proves live Sim Hours behaviour. `tests/test_factory_contract.py` covers the advertised `submit_order` schema, required-field rejection, duplicate orders, HTTPS-only release URLs, and `report_change_live` endpoints.
