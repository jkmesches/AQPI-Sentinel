"""Plain-English names for check_ids.

Mirrors frontend/src/lib/format.ts's `prettyCheckLabel` so emails, push
payloads, scheduler demote summaries, and the desktop / mobile UI all
use the same vocabulary. Kept manually in sync — if you add or rename
a product or radar, edit both surfaces.

Pure-string, no DB lookups. Designed to be safe to import from any
check module without circular-import risk (no dependency on registry).
"""
from __future__ import annotations

_PRODUCTS: dict[str, str] = {
    "comp_ref":              "Composite Reflectivity",
    "comp_now":              "Composite Nowcast",
    "qpe_15min":             "QPE 15-min",
    "qpe_1hr":               "QPE 1-hour",
    "precip_rate_radar":     "Precipitation Rate",
    "fcst_total_precip":     "Forecast — Total Precipitation",
    "fcst_total_precip_cum": "Forecast — Cumulative Precipitation",
    "fcst_precip_rate":      "Forecast — Precip Rate",
    "fcst_temp":             "Forecast — Temperature",
    "water_level":           "Water Level",
    "water_depth":           "Water Depth",
    "max_water_level":       "Max Water Level",
    "max_water_depth":       "Max Water Depth",
}

_L0_TARGETS: dict[str, str] = {
    "tls_cert":               "TLS certificate",
    "origin_alive":           "Origin reachable",
    "public":                 "Public dashboard page",
    "root_notfound":          "Root URL (404 check)",
    "website_public":         "Public dashboard page",
    "website_root_notfound":  "Root URL (404 check)",
    "internet":               "Sentinel Internet",
    "dns":                    "Sentinel DNS",
}

# Radome's checks, by the last segment of the id. Aspects, never verdicts.
_RADOME: dict[str, str] = {
    "reach": "health endpoint",
    "status": "status document",
    "storage": "data storage",
    "db": "database",
    "catalog": "catalog",
    "mail": "mail",
    "backups": "backups",
    "disk": "disk",
    "logins": "sign-ins",
    "downloads": "downloads",
}

_VECTORS: dict[str, str] = {
    "flowlines":   "Stream flowlines",
    "watersheds":  "Watersheds",
    "stations":    "Stations",
}

_STREAMS: dict[str, str] = {
    "stream":      "Stream gauges (live)",
    "stream_csv":  "Stream gauges (CSV)",
}


def _title(s: str) -> str:
    return s.replace("_", " ").title() if s else ""


def _product(target: str) -> str:
    return _PRODUCTS.get(target) or _title(target)


def product_label(product_id: str) -> str:
    """Public name for one product id. Same table the check labels use, so the
    daily report cannot drift from the dashboard."""
    return _product(product_id)


def pretty_check_label(check_id: str | None, target: str = "") -> str:
    """Return a friendly name for a (check_id, target) pair. Falls back
    to a cleaned-up version of the target when no specific match is
    known, and to the check_id when target is also empty."""
    cid = check_id or ""
    t = target or ""
    if cid.startswith("layer0.tls."):           return "TLS certificate"
    if cid.startswith("layer0.origin."):        return "Origin reachable"
    if cid.startswith("layer0.website.public"): return "Public dashboard page"
    if cid.startswith("layer0.website.root"):   return "Root URL (404 check)"
    if cid.startswith("layer0.net.internet"):   return "Sentinel Internet"
    if cid.startswith("layer0.net.dns"):        return "Sentinel DNS"
    # Before the generic layer0. branch, whose target table would name all
    # ten checks "Radome".
    if cid.startswith("layer0.radome."):
        aspect = cid.rsplit(".", 1)[-1]
        return f"Radome — {_RADOME.get(aspect) or aspect.replace('_', ' ')}"
    if cid.startswith("layer0."):               return _L0_TARGETS.get(t) or _title(t)
    if cid.startswith("layer1.product."):       return _product(t)
    # LB1/LB2 reuse the same targets as their radarca counterparts, so _PRODUCTS needs
    # no new entries — only a suffix making the two distinguishable in an email or push
    # payload, where the stage name is not adjacent.
    if cid.startswith("layer1.backend."):       return f"{_product(t)} — backend"
    # The CoSMoS cycle manifest (wiki plans/74- items 3 and 11). Aspects, never
    # verdicts, as the composite-input label below explains.
    if cid == "layer1.model.cycle":
        return "CoSMoS — cycle outcome"
    if cid == "layer1.model.manifest":
        return "CoSMoS — cycle manifest age"
    if cid == "layer1.flow.forecast":
        return "Stream gauges — forecast file"
    if cid == "layer1.flow.observed":
        return "Stream gauges — observations file"
    if cid.startswith("layer1.stream."):        return "Stream Reach canary"
    if cid.startswith("layer1.vector."):        return _VECTORS.get(t) or _title(t)
    if cid.startswith("layer2.radar."):         return t or cid
    # Both fleet correlation checks, BEFORE the layer2.backend. branch. The
    # backend one fell into it and read "radar-fleet — backend arrival": a
    # correlation verdict labelled as an arrival reading, which is precisely
    # what it is not. These strings go into emails and push payloads where no
    # stage name sits next to them, so the label is all the reader gets.
    if cid == "layer2.backend.fleet":           return "Radar fleet — correlation"
    if cid == "layer2.xband.fleet":             return "X-band fleet — correlation"
    if cid.startswith("layer2.backend."):       return f"{t or cid} — backend arrival"
    # LB3, BEFORE the generic layer3. branch, which was written for the
    # overlay-parity check and caught these: layer3.composite.* and
    # layer3.backend.drops both rendered as "Overlay reconcile — …", which
    # describes nothing either of them does.
    #
    # The label does not change with the source. "in composite" versus
    # "offered to composite" is carried by the summary; a label that flipped
    # when the receipt fallback engaged would read as a different check.
    # "composite input", NOT "in composite" — a label names the aspect being
    # watched and never asserts a verdict, or it reads as a false statement on
    # a failing row. See the matching comment in format.ts.
    if cid.startswith("layer3.composite."):     return f"{t or cid} — composite input"
    # "staged", not "staging" or "input" — the aspect is whether this radar's
    # volumes are STAGED where the composite will look, and the word has to
    # distinguish it from the composite-input row directly above it in the same
    # radar group. Those two watch adjacent stages and a reader has to be able
    # to tell them apart at a glance.
    if cid.startswith("layer3.input."):         return f"{t or cid} — staged for composite"
    if cid == "layer3.echo.fleet":
        return "Radars — echo in rain"
    if cid.startswith("layer3.echo."):
        return f"{t or cid} — echo in rain"
    # QPE is what the script produces; DROPS is only where it lands.
    if cid == "layer3.backend.drops":            return "QPE producer"
    if cid.startswith("layer3."):               return f"Overlay reconcile — {_product(t)}" if t else "Overlay reconcile"
    if cid.startswith("layer4.xband."):         return t or cid
    if cid.startswith("layer4."):               return _product(t)
    return _title(t) if t else cid
