"""Layer 1：数据接入与防穿越存储层（支持全球实时网关与 Pinnacle 历史长库双轨）。"""

from .schema import MatchRecord
from .storage import FairOddsStore
from .football_data_uk import EXTRA_NEW_LEAGUES, EPL_DEFAULT_SEASONS, FootballDataUKLoader
from .sporttery_realtime import (
    COMPETITION_IMPORTANCE_WEIGHTS,
    DEFAULT_NEUTRAL_COMPETITIONS,
    INTERNATIONAL_COMPETITIONS,
    LEAGUE_STRENGTH_PRIOR,
    MAINSTREAM_TOURNAMENT_CATEGORIES,
    SportteryRealtimeCollector,
    UpcomingFixture,
    compute_team_tier_priors,
    import_legacy_sporttery_history,
    pool_for_competition,
)

from .squad_valuation import (
    NATIONAL_TEAM_SQUAD_VALUES_MEUR,
    build_national_team_priors,
    get_national_squad_value_meur,
    squad_value_to_log_prior,
)

__all__ = [
    "MatchRecord",
    "FairOddsStore",
    "FootballDataUKLoader",
    "EPL_DEFAULT_SEASONS",
    "EXTRA_NEW_LEAGUES",
    "SportteryRealtimeCollector",
    "UpcomingFixture",
    "INTERNATIONAL_COMPETITIONS",
    "DEFAULT_NEUTRAL_COMPETITIONS",
    "COMPETITION_IMPORTANCE_WEIGHTS",
    "LEAGUE_STRENGTH_PRIOR",
    "MAINSTREAM_TOURNAMENT_CATEGORIES",
    "pool_for_competition",
    "import_legacy_sporttery_history",
    "compute_team_tier_priors",
    "NATIONAL_TEAM_SQUAD_VALUES_MEUR",
    "get_national_squad_value_meur",
    "squad_value_to_log_prior",
    "build_national_team_priors",
]
