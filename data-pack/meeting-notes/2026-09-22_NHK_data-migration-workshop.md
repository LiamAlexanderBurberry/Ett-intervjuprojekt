---
project: NHK
customer: Nordhavn Kommune
meeting: Data migration workshop
date: 2026-09-22
source: SharePoint /sites/Onboarding-NHK/Shared Documents/Meeting notes
attendees: Erik Haugen (CatalystOne), Tone Rasmussen (Nordhavn HR), Lise Moe (Nordhavn Payroll)
---

# NHK data migration workshop, 22 September 2026

## Summary
- Walked through payroll code mapping. 212 of 240 pay codes mapped. The remaining 28 are legacy codes Lise needs to confirm are no longer in use.
- Duplicate employee number fix is done but not yet verified. Verification happens in test run 2.
- Lise pasted a sample from the payroll file into the meeting chat so we could check the format of the salary fields. Copied below as it was shared:

```
EmpNo;Name;Department;MonthlySalaryNOK;Tariff
10231;Kari Nordmann;Helse og omsorg;48 750;KS-SFS2305
10232;Ola Hansen;Helse og omsorg;52 100;KS-SFS2305
10233;Aisha Karimi;Oppvekst;46 900;KS-SFS2305
10234;Tor Eriksen;Teknisk drift;55 300;KS-SFS2305
10235;Marte Bakke;Oppvekst;44 250;KS-SFS2305
10236;Jens Olsen;Administrasjon;61 800;KS-SFS2305
```

- The format works. Thousand separators are spaces, which our import handles.

## Decisions
- Legacy pay codes not confirmed by 29 September will be excluded from migration.

## Actions
- Lise: confirm the 28 legacy codes (due 29 Sep).
- Erik: prepare test run 2 for 2 October.
