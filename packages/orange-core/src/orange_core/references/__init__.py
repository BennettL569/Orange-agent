"""The project's reference library outside the writing job (plan §5.1, §5.2.1, §5.11;
``docs/dev/REFERENCES.md``): add known works with verification, bring the works research points name into
the library, confirm works no database knows, re-check retraction status, and fetch open-access full text
into ``references/pdf/`` and ``references/parsed/``.

``references/library.json`` (:class:`~orange_core.literature.library.Library`) stays the authoritative
store; :class:`~orange_core.references.service.ReferenceService` is the one place that changes it on the
user's behalf. This package never imports :mod:`orange_core.papers` (papers imports it).
"""
