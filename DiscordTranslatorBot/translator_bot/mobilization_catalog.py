"""Reference objectives, based on the public Toolkit catalog (2026-12-19).

The catalog does not establish which objectives appear on the shared board.
"""

from __future__ import annotations

from dataclasses import dataclass

SOURCE_URL = "https://ks-toolkit.com/data/events/alliance-mobilization/"
SOURCE_DATE = "2026-12-19"

# English and Japanese descriptive labels, rather than official UI translations.
CATEGORIES = {
    "speedup": ("Speedups", "加速"),
    "gathering": ("Resource gathering", "資源採集"),
    "beast": ("Beast defeats", "野獣討伐"),
    "terror": ("Terror defeats", "Terror討伐"),
    "gems": ("Gem spending", "宝石消費"),
    "topup": ("Purchase points", "購入ポイント"),
    "hero_shard": ("Mythic hero shards", "伝説英雄の欠片"),
    "training_power": ("Troop power", "兵士戦力"),
    "forgehammer": ("Hero gear hammers", "英雄装備の鍛造槌"),
    "governor_gear": ("Governor gear score", "領主装備評価"),
    "governor_charm": ("Governor charm score", "領主宝石評価"),
    "truegold": ("Truegold upgrades", "真金建築強化"),
}


@dataclass(frozen=True)
class Mission:
    id: str
    category: str
    english: str
    japanese: str
    target: int
    unit: str
    points: tuple[int, int, int]

    def points_for(self, multiplier: int | None) -> int | None:
        if type(multiplier) is not int or multiplier not in (100, 120, 200):
            return None
        return self.points[(100, 120, 200).index(multiplier)]

    @property
    def display(self) -> str:
        return (
            f"{self.japanese} / {self.english} {self.target:,}{self.unit} "
            f"({self.points[0]}pt)"
        )


# Each row records target, base points, 120% points, and 200% points.
_SPEEDUP_TIERS = (
    (900, 160, 200, 320),
    (1800, 220, 270, 440),
    (3600, 300, 360, 600),
    (7200, 450, 540, 900),
)


def _missions() -> tuple[Mission, ...]:
    groups = [
        (
            "speedup_construction",
            "speedup",
            "Construction speedups",
            "建築加速",
            "m",
            _SPEEDUP_TIERS,
        ),
        (
            "speedup_training",
            "speedup",
            "Troop speedups",
            "訓練・昇格加速",
            "m",
            _SPEEDUP_TIERS,
        ),
        (
            "speedup_research",
            "speedup",
            "Research speedups",
            "研究加速",
            "m",
            _SPEEDUP_TIERS,
        ),
        ("speedup_any", "speedup", "Any speedups", "任意の加速", "m", _SPEEDUP_TIERS),
        (
            "gathering",
            "gathering",
            "Gather resources",
            "資源採集",
            "",
            (
                (10000000, 120, 150, 240),
                (15000000, 150, 180, 300),
                (20000000, 180, 220, 360),
                (25000000, 210, 260, 420),
                (30000000, 240, 290, 480),
            ),
        ),
        (
            "beast",
            "beast",
            "Defeat beasts",
            "野獣討伐",
            "",
            (
                (5, 120, 150, 240),
                (10, 160, 200, 320),
                (15, 200, 240, 400),
                (20, 240, 290, 480),
                (30, 300, 360, 600),
            ),
        ),
        (
            "terror",
            "terror",
            "Defeat Terror",
            "Terror討伐",
            "",
            ((5, 200, 240, 400), (10, 300, 360, 600)),
        ),
        (
            "gems",
            "gems",
            "Spend gems",
            "宝石消費",
            "",
            (
                (5000, 200, 240, 400),
                (10000, 280, 340, 560),
                (15000, 360, 440, 720),
                (30000, 460, 560, 920),
                (50000, 670, 810, 1340),
            ),
        ),
        (
            "topup",
            "topup",
            "Purchase points",
            "購入ポイント",
            "",
            (
                (2500, 240, 290, 480),
                (7500, 400, 480, 800),
                (12500, 500, 600, 1000),
                (25000, 750, 900, 1500),
                (50000, 1050, 1260, 2100),
            ),
        ),
        (
            "hero_shard",
            "hero_shard",
            "Mythic hero shards",
            "伝説英雄の欠片",
            "",
            ((10, 200, 240, 400), (30, 320, 390, 640), (68, 490, 590, 980)),
        ),
        (
            "training_power",
            "training_power",
            "Raise troop power",
            "兵士戦力増加",
            "",
            ((15000, 130, 160, 260), (30000, 210, 260, 420), (120000, 430, 520, 860)),
        ),
        (
            "forgehammer",
            "forgehammer",
            "Use gear hammers",
            "英雄装備の鍛造槌",
            "",
            ((10, 300, 360, 600), (20, 400, 480, 800), (35, 550, 660, 1100)),
        ),
        (
            "governor_gear",
            "governor_gear",
            "Raise gear score",
            "領主装備評価増加",
            "",
            ((3000, 250, 300, 500), (6000, 350, 420, 700), (8900, 430, 520, 860)),
        ),
        (
            "governor_charm",
            "governor_charm",
            "Raise charm score",
            "領主宝石評価増加",
            "",
            (
                (600, 200, 240, 400),
                (1200, 260, 320, 520),
                (2500, 340, 410, 680),
                (4900, 440, 530, 880),
            ),
        ),
        (
            "truegold",
            "truegold",
            "Truegold upgrades",
            "真金建築強化",
            "",
            (
                (50, 290, 350, 580),
                (80, 380, 460, 760),
                (100, 420, 510, 840),
                (150, 500, 600, 1000),
            ),
        ),
    ]
    return tuple(
        Mission(
            f"{objective}_{target}",
            category,
            english,
            japanese,
            target,
            unit,
            (base, bonus, double),
        )
        for objective, category, english, japanese, unit, tiers in groups
        for target, base, bonus, double in tiers
    )


MISSIONS = {mission.id: mission for mission in _missions()}
SELECTORS = {
    **{f"category:{key}": f"{ja} / {en} (all)" for key, (en, ja) in CATEGORIES.items()},
    **{f"mission:{key}": mission.display for key, mission in MISSIONS.items()},
}


def possible_missions(
    category: str, points: int, multiplier: int | None
) -> tuple[str, ...]:
    """Return possible IDs for a separately supplied score, never a verification."""
    if category not in CATEGORIES or type(points) is not int or points <= 0:
        return ()
    return tuple(
        mission.id
        for mission in MISSIONS.values()
        if mission.category == category and mission.points_for(multiplier) == points
    )
