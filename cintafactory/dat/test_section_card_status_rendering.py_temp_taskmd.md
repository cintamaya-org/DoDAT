# Section card status rendering tests

`SectionCardStatusRenderingTests.render_card` builds minimal template context and renders the shared DAT section card.

`test_locked_existing_and_future_sections_show_lock_without_validation_claim` renders an existing section slug and an unrecognized future section slug with `status_locked=True`; each output must show a neutral “Verrouillée” badge, the workflow lock reason, and no blue status chip or false section-validation claim.

`test_unlocked_section_has_no_status_chip_or_stale_label` renders a non-locked section with stored status `en_cours`; output must omit both the blue chip and its old “En cours” label.

`SectionLockMessageTests` checks messages for legacy in-progress workflow pins, approved and rejected graph terminals, and archived graph instances. It also checks archived graph instances are considered locked. Workflow lookups are mocked; tests do not touch stored records.
