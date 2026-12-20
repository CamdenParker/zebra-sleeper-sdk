"""League-specific Sleeper projections and sportsbook adjustments."""

import math

from .props import _KICKER_FIELDS, PropEstimate

_DEF_FIELDS = {
    "points_allowed": "pts_allow",
    "yards_allowed": "yds_allow",
    "team_sacks": "sack",
    "team_safeties": "safe",
}


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _weighted_points(
    stats: dict, settings: dict, overrides: dict[str, float] | None
) -> float | None:
    if overrides is not None:
        stats = {**stats, **overrides}
    terms = []
    matched = False
    for field, raw_value in stats.items():
        weight = _finite_number(settings.get(field))
        value = _finite_number(raw_value)
        if not weight or value is None:
            continue
        terms.append(value * weight)
        # A prop score requires at least one market the league actually scores.
        if overrides is None or field in overrides:
            matched = True
    return math.fsum(terms) if matched else None


def _idp_points(
    projection: object,
    scoring_settings: object,
    overrides: dict[str, float] | None = None,
) -> float | None:
    if not isinstance(scoring_settings, dict):
        return None
    stats = projection if isinstance(projection, dict) else {}
    return _weighted_points(
        {k: v for k, v in stats.items() if isinstance(k, str) and k.startswith("idp_")},
        scoring_settings,
        overrides,
    )


def _kicker_overrides(
    stats: dict[str, float], props: dict[str, PropEstimate]
) -> dict[str, float]:
    lines = {
        field: props[key]["value"]
        for key, field in _KICKER_FIELDS.items()
        if key in props
    }
    # A kicking total is real points (3 per FG), never an additional fantasy bonus.
    total = props.get("kicking_totalPoints")
    if total and len(lines) < 2:
        points = total["value"]
        if "fgm" in lines:
            lines["xpm"] = max(0, points - 3 * lines["fgm"])
        elif "xpm" in lines:
            lines["fgm"] = max(0, points - lines["xpm"]) / 3
        else:
            baseline = 3 * stats.get("fgm", 0) + stats.get("xpm", 0)
            if baseline > 0:
                lines = {
                    k: stats[k] * points / baseline
                    for k in ("fgm", "xpm")
                    if k in stats
                }
    if "fgm" in lines:
        # Preserve the projected distance mix and leave projected misses alone.
        buckets = {
            k: v for k, v in stats.items() if k.startswith("fgm_") and k[4:5].isdigit()
        }
        made = sum(buckets.values())
        if made > 0:
            lines.update({k: v * lines["fgm"] / made for k, v in buckets.items()})
        if stats.get("fgm", 0) > 0 and "fgm_yds" in stats:
            lines["fgm_yds"] = stats["fgm_yds"] * lines["fgm"] / stats["fgm"]
    return lines


def _allowance_tiers(field: str, amount: float, settings: dict) -> dict[str, float]:
    """Replace all league scoring tiers together when a team total changes."""
    tiers = {}
    for key in settings:
        if not key.startswith(field + "_"):
            continue
        band = key[len(field) + 1 :]
        if band.endswith("p") and band[:-1].isdigit():
            applies = amount >= int(band[:-1])
        elif band == "0":
            applies = amount == 0
        else:
            low, _, high = band.partition("_")
            if not low.isdigit() or not high.isdigit():
                continue
            applies = int(low) <= amount < int(high) + 1
        tiers[key] = float(applies)
    return tiers


def _special_teams_points(
    position: str,
    projection: object,
    scoring_settings: object,
    props: dict[str, PropEstimate] | None = None,
) -> float | None:
    """Score K or D/ST from Sleeper stats, optionally substituting priced markets."""
    if not isinstance(scoring_settings, dict) or props == {}:
        return None
    raw = projection if isinstance(projection, dict) else {}
    stats = {
        k: v
        for k, value in raw.items()
        if isinstance(k, str) and (v := _finite_number(value)) is not None
    }
    overrides = None
    if position == "K":
        stats = {k: v for k, v in stats.items() if k.startswith(("fg", "xp"))}
        for kick in ("fg", "xp"):
            attempts, makes = stats.get(kick + "a"), stats.get(kick + "m")
            if attempts is not None and makes is not None:
                stats.setdefault(kick + "miss", max(0, attempts - makes))
        if props is not None:
            overrides = _kicker_overrides(stats, props)
    else:
        if props is not None:
            overrides = {
                field: props[key]["value"]
                for key, field in _DEF_FIELDS.items()
                if key in props
            }
        for field in ("pts_allow", "yds_allow"):
            if overrides is not None and field in overrides:
                overrides.update(
                    _allowance_tiers(field, overrides[field], scoring_settings)
                )
            elif field in stats and not any(k.startswith(field + "_") for k in stats):
                stats.update(_allowance_tiers(field, stats[field], scoring_settings))
    return _weighted_points(stats, scoring_settings, overrides)


def _projected_points(
    projection,
    player_id: str,
    points_field: str,
    scoring_settings: object = None,
    *,
    position: str | None = None,
) -> float | None:
    """One projection record's points for the field, or None without a value."""
    points = None
    if isinstance(projection, dict):
        # Generic PPR totals omit custom defensive and kicking weights.
        if position in ("K", "DEF"):
            points = _special_teams_points(position, projection, scoring_settings)
        else:
            points = _idp_points(projection, scoring_settings)
        if points is not None:
            return points
        value = projection.get(points_field)
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise RuntimeError(
                    f"Sleeper returned invalid projected points for player {player_id}."
                )
            points = float(value)
    return points
