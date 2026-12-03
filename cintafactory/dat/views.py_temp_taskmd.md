# DAT view status and lock notes

## Section lock state

`section_lock_message(dat)` reads the DAT's pinned workflow instance. Legacy workflow pins return an archived-workflow explanation, with approved and refused legacy states named explicitly. Graph workflow capabilities return approved, refused, or closed wording; graph instances marked archived are also read-only.

`section_is_locked(status_info, dat=...)` preserves the terminal-capability check and also recognizes archived workflow instances through `section_lock_message`. `status_info` remains accepted for existing callers; lock state comes from the workflow instance.

## Payload and status rendering

`build_section_payload(...)` computes the lock message once per DAT request. Its section containers expose `status_locked` and `status_lock_message`; those values disable section editing, section status updates, validation actions, reserve actions, and attachment uploads. The legacy section progress values remain separate from workflow lifecycle state.

`build_validation_section_rows(...)` withholds responsible-validation and reserve actions for terminal, archived, or otherwise locked DATs.

## Mutation guards

Section status, responsible status, reserve, reserve clear, subsection edits, attachment upload/removal, and schema diagram mutation views call `section_is_locked` before writing. This keeps archived nonterminal workflow pins read-only as well as terminal workflow states.
