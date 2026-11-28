# Contacts and calendars (schema `pim`)

`strata-takeout-pim` loads contacts and calendars from several sources into **one** set of tables, so a person or an appointment is queried the same way whichever export it came from. Each row keeps all of its data: typed columns for the common fields plus `raw` with the source's own text (the vCard, the VEVENT).

Inputs, passed in by the job (no defaults): `ingest ACCOUNT PATH` or setting `pim_accounts` (`id[:label]=path,...`).
- a vCard file or a folder of them (`source = vcard`): Google Takeout's `Contacts/` has one folder per group, each repeating the same people. A card seen again (same UID, else same name and values) is one person whose `categories` gain the folder name; the folder of the biggest file (the "all contacts" one) is not a group.
- an `.ics` file or a folder of them (`source = ical`), one `calendars` row per file (name from `X-WR-CALNAME`, else the file name).
- an Outlook `.pst` (`source = pst`): libpst's `readpst -cv` writes contacts as .vcf and calendar folders as .ics; the same parsers read them (setting `pim_readpst`, scratch folder `pim_workdir` or `--workdir`).
Loads are idempotent: size and mtime of the input are kept in `sources`; a changed input replaces its (account, source) rows in one transaction.

Tables: `contacts`, `contact_values` (kind phone | email | address | url | date | profile | other, label, value), `calendars`, `events` (UTC times, `tz`, `all_day`, `rrule`, `exdates`, `recurrence_id`, organiser, ...), `event_attendees`. Alarms, conference links and vendor properties stay in `events.raw`.

**Not merged:** a person two sources know is two rows. `unified.contacts_all` and `unified.events_all` (`strata-takeout-unified build`) list `pim` and the phone backup's native `iphone` tables side by side with a `platform` column and the source id to join back.

Limits: only VEVENT is read (no tasks or journals); a timezone name Python does not know (a vendor `GMT Standard Time`) is kept in `tz` and the time read as UTC; Outlook contacts through readpst carry what its vCard output has (names, e-mail, phones, addresses), not every Outlook property.
