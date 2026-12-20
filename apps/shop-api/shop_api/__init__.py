"""shop-api: a deliberately small checkout service used as the Proving Ground demo target.

Stdlib only. The point is not the business logic but the operational surface: probes,
metrics, graceful shutdown and a dependency call wrapped in the usual resilience patterns,
so that chaos experiments and SLO math have something real to measure.
"""

__version__ = "1.4.2"
