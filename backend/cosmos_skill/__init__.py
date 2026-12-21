"""Daily skill score of the CoSMoS water-level forecast against NOAA gauges.

`scoring` is the pure core: it pairs station-file values with observations and
computes the scores, the same way the offline tool `cosmos-skill` does. `his`
reads the station files and `coops` talks to NOAA. `job` scores one UTC day
from those two, `store` keeps the result in Postgres, and `task` runs the job
once a day. Nothing here is imported unless the profile runs CoSMoS.
"""
