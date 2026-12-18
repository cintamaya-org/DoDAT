# Section card template notes

`dat_section_card.html` renders the shared DAT section card used for every section.

## Status display

- `container.has_status` enables the section status badge and actions.
- The blue section status chip is not rendered for any section.
- When `container.status_locked` is true, render a neutral “Verrouillée” badge for sections with status and render `container.status_lock_message` independently of section status support.
- The status value is display-only here; this template does not update stored section status data.

## Other context

The template reads `container.section`, `container.parts`, `container.section_responsibles`, and attachment fields to render section content. It includes the sub-section and attachment partials. `dat`, workflow, and status action context support links and actions elsewhere in the card.
