# LaptopList design

## Country context

LaptopList is a multi-country application. An operator views and edits exactly one country at a time. A persistent country selector identifies Greece or Bulgaria throughout the application, including record cards, imports, BI and the power-user page. Each tab carries its country in the URL so links and simultaneous sessions keep their own context. Switching country closes the current record and starts the same page in the destination country.

The backend requires an explicit country on every data request. It scopes record lookups, assignments, history, commands, planning assumptions, import previews, exports, backups and restores to that country. The team shares one SQLite database. A mixed-country workbook or AD roster contributes only the selected country’s rows. A workbook laptop without a country is counted as skipped. A laptop can reference a holder from a different country by UPN. The laptop card shows the holder without opening a foreign profile. Import the holder in their home country first. The preview identifies any row awaiting that step.

## Fleet BI

Show model year, approximate workbook age, total laptops, AT_USER, IN_SERVICE, FREE and the subset of free laptops explicitly marked “No Issues”. Use the current calendar year and the workbook’s age bands. Unknown or future model years get a separate row and do not enter age-based estimates. Other lifecycle statuses are outside this planning table.

Fresh stock is issue-free, free inventory in the four most recent model years. The two replacement scenarios cover approximately five years and older and four years and older. Each adds expected new employees to the number due for replacement and deducts fresh stock. A surplus yields zero purchases. Multiply the remaining quantity by the average unit cost in euros. Both editable assumptions recalculate the forecast immediately. Saving them records a revision-checked command for the active country.

Use the country’s laptop register once it contains laptops. On the local workstation an empty register can display a clearly labelled, read-only preview calculated from the saved workbook. Previewing leaves the import pending.

## Laptop status filters

Open the laptop register with only AT_USER selected. Each status toggles independently. Show laptops matching any selected status, subject to the current country and search. All selects every status and clears the selection when all are already selected. An empty selection shows no laptops. Opening a record and returning preserves the selection.

## Two primary registers

Laptops and People are the two starting points for an operator. A laptop enters the register when purchased and remains identifiable through receipt, allocation, repair and decommissioning. Its hostname is its asset tag and preferred display name. Laptop lists are ordered by the number in the hostname, and any letters before that number are ignored. A person enters when they join or when IT first manages their equipment. Their record remains available after departure so outstanding laptops can be recovered.

Show people as the first four characters of their given name, a period, a space and their full surname. Use the whole given name when it has fewer than four characters. For example, Alexandra Stone appears as **Alex. Stone**. The UPN distinguishes people with similar names. A workbook identity without usable names displays its UPN until its profile is completed.

Design for creation and everyday lifecycle changes. Show all reusable hardware specifications and the serial number on the initial laptop form. When the same operator created a laptop within the preceding five days, prefill manufacturer, model, CPU, RAM, disk and year from that creation. Exclude identifiers, assignee, status, location and notes from these defaults. The backend supplies the form defaults and applies them to omitted specifications in JSON creation commands.

The laptop card prioritizes status, handover and return. A separate edit action opens hardware and identity fields. People cards prioritize current employment status, allocated laptops and departure follow-up. Contact details and city have a separate edit action. A person leaving the company can still owe a laptop. Returning it is a separate recorded action. A newly received laptop can remain unassigned until handover. The register tracks inventory status throughout this period and has no separate preparation workflow.

## People, ownership and assignments

* People have first name, last name, UPN, additional email addresses, city and an optional contact phone. Store the phone as text to retain international prefixes and leading zeros. IT can edit it on any person profile. People CSV, workbook exports and SQLite backups include it. When backfilling from dated contact lists, match existing people by verified company email or UPN, document the source date beside the value and give newer verified data precedence. The configured UPN domain determines country. Additional email addresses use the configured contact email domain. A complete profile has at least one additional address. The Greek cities are Athens and Thessaloniki. The Bulgarian city is Sofia.
* The name check compares the firstname.lastname part of a UPN with the first and last name on the record, and warns when they differ. Only the UPN is compared. Addresses listed in `name_rule_exceptions` are not checked. A UPN on the contact email domain is reported as ambiguous rather than invalid, because it does not show the country.
* The AD employee CSV is authoritative for full employees. Match by UPN. It creates employees, confirms previously unverified identities, and updates employee names and company status. A disabled account or a Leavers OU means the person has left. A partial CSV affects only listed people. Marking absentees as left requires the operator to identify a complete roster and explicitly confirm its country scope. Manual non-employees outside that roster retain their classification and status.
* IT creates and maintains non-employees manually. They may have zero or more assigned laptops. An active full employee with zero laptops appears under **Needs laptop**. Each assignment is a reference to a person. Related screens display the same assignment from either record.
* A person normally holds one laptop. Every additional handover requires explicit verification of the recipient, the new hostname and the other laptops currently assigned to them. The backend checks the exact set again inside the write transaction. This applies to forms, pasted commands and bulk imports. A previous exception confers no standing permission.
* A transfer appears in the histories of the laptop, the previous holder and the recipient. Moving a laptop to FREE releases the holder and clears its location. RETIRED is the single status for laptops removed from use. Retirement requires a reason. Existing disposal records and historical import labels map to RETIRED, with prior history preserved. A departed person cannot receive a new assignment.
* An inventory workbook can establish an existing assignment but cannot establish full employment. Workbook-only identities carry **Unverified** until matched to AD or completed as manual non-employees. Incomplete source profiles are visible for follow-up. Missing names, cities and email addresses must never be invented.

## Short comments and history

Each action produces a timestamped history entry with the operator and a short description. Every changed business field also gets its own entry with the old and new values. The operator may add a separate short comment during an action or afterward. Comments support up to 1,000 characters and timestamps use UTC.

A comment can belong to a whole record or to the current value of a particular field. Show a keyboard-focusable information icon next to a value with attached comments. Hovering or focusing it reveals the comments. Changing that field retires its icons even if the value later changes back. Editing another field preserves them. All comments remain in history.

Place the paginated, newest-first history at the bottom of both record cards. The laptop and people registers, comparison results, card histories and power-user command log each show 400 entries per page.

## Backend command boundary

The browser renders records, collects input, presents previews and asks for confirmation. The Python backend owns identity, validation, lifecycle transitions, defaults, directory membership, assignment checks, revision checks and audit history. SQLite is the shared source of application state. All persisted changes use the backend JSON command dispatcher. File imports enter through the same command boundary and apply the same entity handlers as an interactive edit.

A command has a `type` and a `data` object. The register pages, record cards, data exchange and power-user page have a single-line command input below the page content. A failed command keeps its text and shows a red, explicitly labelled alert beside the input. **Ctrl+/** focuses it. Accept a single object, a JSON array, or several adjacent JSON objects separated by whitespace. A batch commits atomically. An invalid command rolls back preceding commands in that batch. The log distinguishes applied, rejected and rolled-back commands. Commands after the rejection were never executed.

An update addresses the current target by ID, hostname or UPN, and includes its revision. Concurrent changes require a fresh read before retrying. Store the operator, UTC time, command, outcome and result. The power-user page provides a copy button and a read-only agent prompt covering the model, command syntax, field constraints and verification rules.

## Data exchange and development

Import and export laptop and people records in common spreadsheet formats. Preview changes before applying them. A workbook export includes both registers, histories and the command log. SQLite backup and administrator-only restore cover the active country, including its planning assumptions. Restore retains a recovery copy and preserves the command audit trail.

Compare an AD computer, Intune or ServiceNow device export against the current register on demand. A comparison is read-only. Keep its file and results transient. An external device assignment is evidence for review and never becomes a person's assignment automatically.

This development version starts with a fresh schema. The original workbook is supported as an explicit inventory import. Older development databases can be retained separately.

## Validation and operator review

The backend evaluates the same field findings on historical data and on proposed changes. Valid manufacturer serials identify one laptop across both countries and all lifecycle states, including archived records without a confirmed country. Compare case-insensitively after trimming outer whitespace. Use an empty field for an unknown serial. Keep historical conflicts visible until an operator verifies the physical asset. A correction or an unrelated edit can proceed without legitimising a new conflict. Forms, commands and imports use the same serialized SQLite write transaction.

Register rows and cards mark every implicated field. Errors use dark red on pale red with an exclamation mark, warnings use amber with a triangle. The explanation is available on hover, keyboard and touch. Choosing Errors or Warnings first includes all statuses in the active country. The laptop register puts model year immediately after hostname and uses the workspace country selector as its country label. Compact CPU, RAM and Disk columns sit together. The CPU column uses short family labels such as i7, R7, R5 AI or Ultra 7. Cards and exports preserve the full hardware values. Pure numbers in the original RAM and disk columns are GB.

Verify handovers, physical returns, cross-country assignments, duplicate names or email aliases, major hardware issues and material identity changes against the exact records named in the warning. A fresh confirmation is required for a changed proposal. Additional assignments still require the recipient's current list of laptops. Keep missing CPU, disk or model details, unknown serials, employee equipment gaps, outstanding returns and missing service or special-use notes visible for follow-up. In the register and laptop cards, model age is the current calendar year minus the model year. Highlight four years in gold, five in deep orange and six or more in red. Younger years use regular text. RAM below 12 GB is red, 12 to under 16 GB is amber, 16 to under 32 GB is neutral and 32 GB or more is blue. These visual guides are separate from findings and confirmations. Unknown values stay plain and negative capacities remain invalid. Unusual disk capacities can trigger warnings, including a fourfold difference from the median of at least four devices of the same model. Repair ticket exports support the original PCnr header. Source names and operator-supplied export dates accompany temporary comparison findings. Dismissing an export or refreshing the data clears those findings.

AD imports provide a separate confirmation when at least three active people would leave and this affects at least 20% of active employees or ten people. Show the departure and outstanding-laptop counts before applying. An incomplete roster never marks absent people as left. Imports identify skipped country rows and reject ambiguous identities. Restores reject newly introduced blocking findings and preserve the current database if validation fails.
