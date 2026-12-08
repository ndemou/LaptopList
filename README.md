# LaptopList

LaptopList is a shared SQLite inventory for laptops, people, handovers and departures. Choose Greece or Bulgaria, then open **Laptops**, **People**, or **Fleet BI**. Each browser tab has one active country. The operating rules and command contract are in [DESIGN.md](DESIGN.md).

## Run locally

Install Python 3.10+ and the packages in `requirements.txt`, then run `python app.py --open`. On Windows you can also double-click **Start LaptopList.cmd**. The app listens at `http://127.0.0.1:18476/`. The development database is `%LOCALAPPDATA%\LaptopList\laptoplist.sqlite3`.

To choose a separate workspace or port, run:

```bat
python app.py --db "C:\Inventory\laptoplist-dev.sqlite3" --port 18478 --open
```

## Workspace settings

The defaults use reserved example domains. To use your organization’s domains, create `settings.local.json` in the default data directory or set `LAPTOPLIST_CONFIG` to an external settings file. Configure the domains before opening an existing database or importing people.

```json
{
  "upn_domains": {"GR": "gr.example", "BG": "bg.example"},
  "extra_email_domain": "mail.example"
}
```

Set `name_rule_exceptions` to a list of UPN addresses that the name check should not flag. Set `data_dir` in the same file to keep the default database and workbook path file in a different directory. Set `LAPTOPLIST_CONFIG` to an unused path to run the test suite with the example defaults.

## Load and review data

A new database starts empty. Test fixtures generate fictional records in temporary databases. To show the saved-workbook preview locally, set `LAPTOPLIST_WORKBOOK` to a workbook outside the checkout, or save its path on a single line in `workbook-path.txt` beside the default database.

* In **Data exchange**, import the authoritative AD employee CSV, then preview and import laptops from the original LaptopList workbook or an inventory export. The preview lists every additional allocation that needs verification.
* The AD CSV accepts `UserPrincipalName`, `GivenName`, `Surname`, and optional `City` (or `l`), `mail`, `proxyAddresses`, `Enabled`, and `DistinguishedName` or `OU`. Separate email aliases with semicolons. Use a roster of full employees. For a complete roster, select its country in the workspace selector and review departures before applying it.
* **Export laptops** and **Export people** produce editable CSVs. Keep their workspace, record ID and revision columns when editing existing records. **Export workbook** includes people, inventory, histories and commands. SQLite backup and restore support a round trip for the selected country, including its planning assumptions.
* Under **Compare device exports**, select a file from AD computers, Intune or ServiceNow. Review exceptions or download the comparison. The input file and findings are never saved to the database.
* **Power user** contains the command log and a copyable prompt with examples. The same command input is available on register pages and record cards.

## Team hosting

Run a single Python process against a local SQLite file on the inventory host and point clients at that service through the IIS gateway. The gateway supplies the operator identity. Configure HTTPS and the Windows access group on the host. The server process accepts the matching `--gateway-origin` and `--gateway-key-file` arguments. The IIS gateway source and configuration template are under `deploy/`. Keep the deployed configuration, key, certificate and database on the host.

## Verify

Run `python -B -m unittest -v test_workflows`. The workflow tests use disposable SQLite databases and loopback HTTP listeners.
