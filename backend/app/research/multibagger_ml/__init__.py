"""ML multibagger scanner: learns from past multibaggers which point-in-time fundamentals and price facts came before them.

Separate from the rules-based ``multibagger_engine`` (which keeps running unchanged). Runs in learning mode until its walk-forward test passes AND the owner turns it on; until then no
card, verdict or confidence score uses it. Methodology: docs/multibagger-ml-methodology.md. Hypothetical research, decision support, not investment advice.

Modules: ``config`` (label, universe floors, frozen pass criteria), ``history`` (provider-neutral history panel: CSV files or the app's own database), ``labels`` (forward multiple with
delisting handling), ``features`` (point-in-time features), ``dataset`` (one row per stock per formation date), ``validate`` (walk-forward test with an embargo, baselines, pass verdict),
``scanner`` (model file, today's scores).
"""
