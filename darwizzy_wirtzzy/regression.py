"""Optional historical Ridge comparison; estimators stay in memory."""

from dataclasses import dataclass
from decimal import Decimal, localcontext
import math

from .baseline import InputError, PlayerSeason, money, season_start, split

FEATURES = ("age_at_cutoff", "minutes", "goals", "assists", "position")
ALPHA = 1.0


def _pipeline():
    # Keep the default median workflow independent of the model extra.
    try:
        from sklearn.compose import ColumnTransformer
        from sklearn.linear_model import Ridge
        from sklearn.pipeline import Pipeline
        from sklearn.preprocessing import OneHotEncoder, StandardScaler
    except ImportError as error:
        raise InputError('Ridge requires the optional model dependencies; install with python -m pip install ".[model]"') from error
    return Pipeline([
        ("features", ColumnTransformer([
            ("numeric", StandardScaler(), [0, 1, 2, 3]),
            ("position", OneHotEncoder(handle_unknown="ignore", sparse_output=False), [4]),
        ])),
        ("ridge", Ridge(alpha=ALPHA, solver="svd")),
    ])


def feature_rows(rows: list[PlayerSeason]) -> list[list]:
    """Only pre-cutoff age, season totals and broad position enter the model."""
    result = []
    for row in rows:
        try:
            numeric = [float(getattr(row, field)) for field in FEATURES[:-1]]
        except OverflowError as error:
            raise InputError("Ridge features exceed the finite numeric range") from error
        if not all(math.isfinite(value) for value in numeric):
            raise InputError("Ridge features must be finite")
        result.append([*numeric, row.position])
    return result


@dataclass
class RidgeFit:
    pipeline: object
    positions: set[str]

    def predict(self, rows: list[PlayerSeason]) -> dict[tuple[str, str], Decimal]:
        eligible = [row for row in rows if row.minutes > 0 and row.position in self.positions]
        if not eligible:
            return {}
        try:
            logs = self.pipeline.predict(feature_rows(eligible))
        except InputError:
            raise
        except (ValueError, FloatingPointError) as error:
            raise InputError("Ridge could not produce finite estimates from these features") from error
        estimates = {}
        for row, log_value in zip(eligible, logs):
            try:
                amount = math.exp(float(log_value))
            except OverflowError as error:
                raise InputError("Ridge produced a nonfinite EUR estimate") from error
            if not math.isfinite(amount) or amount <= 0:
                raise InputError("Ridge produced a nonfinite or nonpositive EUR estimate")
            estimate = Decimal(str(amount))
            # Values that cannot be represented as positive cents are unusable.
            if estimate < Decimal("0.005"):
                raise InputError("Ridge estimate is outside the reportable positive EUR range")
            estimates[(row.player_id, row.season)] = estimate
        return estimates


def fit_training(training: list[PlayerSeason]) -> RidgeFit:
    if len(training) < 2:
        raise InputError("Ridge requires at least two eligible historical training rows")
    pipeline = _pipeline()
    targets = [math.log(float(row.reference_eur)) for row in training]
    try:
        pipeline.fit(feature_rows(training), targets)
    except InputError:
        raise
    except (ValueError, FloatingPointError) as error:
        raise InputError("Ridge could not fit these historical features") from error
    return RidgeFit(pipeline, {row.position for row in training})


def evaluate(rows: list[PlayerSeason], season: str) -> dict:
    from .runs import calculate
    return calculate(rows, season, ("ridge",))["evaluation"]


def compare(rows: list[PlayerSeason], season: str) -> dict:
    from .runs import calculate
    return calculate(rows, season, ("median", "ridge"))["evaluation"]


def lookup(rows: list[PlayerSeason], player_id: str, season: str) -> dict:
    season_start(season)
    row = next((row for row in rows if row.player_id == player_id and row.season == season), None)
    if row is None:
        raise InputError(f"Player-season not found: {player_id} / {season}")
    training, _ = split(rows, season)
    model = fit_training(training)
    estimate = model.predict([row]).get((row.player_id, row.season))
    status = "zero_minutes" if row.minutes == 0 else ("ok" if estimate is not None else "no_training_for_position")
    with localcontext() as context:
        context.prec = 330
        estimate_eur = money(estimate) if estimate is not None else None
        gap_eur = money(estimate - row.reference_eur) if estimate is not None else None
    return {
        "model": "ridge", "player_id": row.player_id, "player_name": row.player_name,
        "season": row.season, "club": row.club, "position": row.position, "status": status,
        "estimate_eur": estimate_eur,
        "reference_eur": money(row.reference_eur),
        "reference_valuation_date": row.reference_valuation_date.isoformat(),
        "signed_gap_eur": gap_eur,
    }
