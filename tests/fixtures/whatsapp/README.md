# WhatsApp webhook fixtures

Built on 2026-10-03 from the example payloads in Meta's webhook reference
(`webhooks/reference/messages/*`), using Meta's own sample ids
(`102290129340398`, `106540352242922`, `16505551234`). They are **documentation-
derived, not captured**: Step 3 of `plans/phase9.5-whatsapp-deployment.md`
captures real payloads from the dev number and adds them here (redacted with
`app.channels.whatsapp_schema.redacted`) so the parser is tested against what
Meta actually sends, not only what its docs show.

`text_with_bsuid.json` and `text_username_adopter.json` follow Meta's
business-scoped user ID (BSUID) reference (`business-scoped-user-ids`) and the
shape of the payload Meta's own webhook **Test** button sent on 2026-10-04:
since April 2026 every message carries `from_user_id` / `contacts[].user_id`,
and a customer who adopts a WhatsApp username arrives with no `from` or
`wa_id` at all.
