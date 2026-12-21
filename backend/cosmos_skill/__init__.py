"""Daily skill score of the CoSMoS water-level forecast against NOAA gauges.

`scoring` is the pure core: it pairs station-file values with observations and
computes the scores, the same way the offline tool `cosmos-skill` does. `his`
reads the station files, in a child process that `k2` starts, and `coops` talks
to NOAA. `job` scores one UTC day from those two, `store` keeps the result in
Postgres, and `task` runs the job once a day. The API routes import `store` on
all profiles, and netCDF4 loads only in the child.
"""
