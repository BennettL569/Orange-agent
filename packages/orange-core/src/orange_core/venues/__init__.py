"""Venue / tier assessment (plan §1.2 R3, D9, D11a, §5.4, §5.21).

* :mod:`~orange_core.venues.schema` — :class:`VenueProfile` (YAML profiles) and expiry rules
* :mod:`~orange_core.venues.systems` — evaluation systems; tiers are ordered only within one system
* :mod:`~orange_core.venues.loader` — :class:`VenueRegistry` (builtin < ~/.orange/venues < workspace)
* :mod:`~orange_core.venues.assess` — the §5.4 judgment flow producing :class:`~orange_core.shared_types.VenueVerdict`
* :mod:`~orange_core.venues.save_rule` — the "keep the point?" rule over the selected targets
* :mod:`~orange_core.venues.importers` — CSV / OpenAlex / ccf-deadlines rank imports and lookups
* :mod:`~orange_core.venues.events` — the ``venues`` projection slice (``venue.*`` events)
"""

from __future__ import annotations
