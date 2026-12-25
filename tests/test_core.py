"""Unit tests for core domain models, catalog, local store, strategies, and Jita export."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from larc.core import (
    AccountBox,
    BlueSlot,
    CareerState,
    GameCatalog,
    LegendCandidate,
    LocalWorkspaceStore,
    ParentAsset,
    RaceCondition,
    RacePlan,
    ShopSkillOffer,
    SkillPolicy,
    TrainingMilestone,
    TrainingOption,
    evaluate_actions,
    optimize_skill_purchases,
    rank_parents,
    select_legend_racer,
    select_legend_target_card,
)
from larc.core.models import WhiteFactor
from larc.core.strategy import LegendCardOption
from larc.integrations import build_jita_priority_map, export_jita_preset_copy


class TestCoreStrategies(unittest.TestCase):
    def test_legend_racer_picks_distance_aptitude_over_high_rating_f(self) -> None:
        # Reproduces 问题.txt #1: top-rated racer has F short aptitude, lower-rated racer has A/S
        candidates = [
            LegendCandidate(index=0, point=(118, 632), distance_grade="F", surface_grade="A", rating=32000),
            LegendCandidate(index=1, point=(278, 632), distance_grade="B", surface_grade="A", rating=31000),
            LegendCandidate(index=2, point=(438, 632), distance_grade="A", surface_grade="A", rating=26500),
            LegendCandidate(index=3, point=(598, 632), distance_grade="S", surface_grade="A", rating=25000),
        ]
        chosen = select_legend_racer(candidates, min_distance_grade="A")
        self.assertIsNotNone(chosen)
        assert chosen is not None
        self.assertEqual(chosen.index, 3)  # S aptitude beats A and F regardless of rating

        # When nobody meets distance A, return None (never select F!)
        only_bad = [LegendCandidate(index=0, point=(118, 632), distance_grade="F", surface_grade="A", rating=35000)]
        self.assertIsNone(select_legend_racer(only_bad, min_distance_grade="A"))

    def test_legend_target_card_prefers_hishi_or_smallest_missing_shards(self) -> None:
        cards = [
            LegendCardOption("A", 0, (100, 300), missing_shards=45),
            LegendCardOption("B", 1, (100, 400), missing_shards=12),
            LegendCardOption("菱曙", 2, (100, 500), missing_shards=None, is_hishi=True),
        ]
        self.assertEqual(select_legend_target_card(cards, prefer_hishi=True).name, "菱曙")
        self.assertEqual(select_legend_target_card(cards, prefer_hishi=False).name, "B")

    def test_skill_optimizer_core_mutual_exclusion_reserve_and_deny(self) -> None:
        race = RaceCondition(id="hanshin-1400", name="阪神1400", course="阪神", meters=1400, surface="turf", turn="顺·内", season="春")
        plan = RacePlan(
            id="test-plan",
            title="阪神1400测试",
            character="真机伶",
            style="pace",
            race=race,
            skill_policy=SkillPolicy(
                core=["短途涡轮", "缺失的核心金技"],
                fallback=["短途齿轮"],
                extra=["顺时针○", "春季优俊少女○", "禁止测试技"],
                deny=["禁止测试技"],
                reserve_sp=450,
            ),
            custom_skills=[
                {"name": "短途涡轮", "kind": "early_late_accel", "distance": "short", "replaces": "短途齿轮", "required": True},
                {"name": "短途齿轮", "kind": "early_late_accel", "distance": "short"},
                {"name": "顺时针○", "kind": "green", "turn": "顺"},
                {"name": "春季优俊少女○", "kind": "green", "season": "春"},
                {"name": "禁止测试技", "kind": "speed"},
            ],
        )
        offers = [
            ShopSkillOffer("短途涡轮", 320),
            ShopSkillOffer("短途齿轮", 150),
            ShopSkillOffer("顺时针○", 90),
            ShopSkillOffer("春季优俊少女○", 90),
            ShopSkillOffer("禁止测试技", 80),
        ]
        res = optimize_skill_purchases(offers, plan, available_sp=900)
        names = [o.name for o in res.selected]
        self.assertIn("短途涡轮", names)
        self.assertNotIn("短途齿轮", names)      # Gold bought -> white automatically skipped!
        self.assertIn("短途齿轮", res.skipped_mutual_exclusion)
        self.assertNotIn("禁止测试技", names)    # Explicitly denied
        self.assertEqual(res.missing_core, ["缺失的核心金技"])
        # 900 - 320 = 580; reserve 450 -> only 130 spendable -> can buy at most one 90-SP green
        self.assertGreaterEqual(res.remaining_sp, 450)

    def test_parent_ranking_enforces_3x3_blue_lineage(self) -> None:
        valid_9pow = ParentAsset(
            name="星云天空",
            blue_lineage=[BlueSlot(stat="power", stars=3), BlueSlot(stat="power", stars=3), BlueSlot(stat="power", stars=3)],
            white_factors=[WhiteFactor(name="顺时针○", stars=3), WhiteFactor(name="顺时针○", stars=2)],
        )
        valid_6pow = ParentAsset(
            name="大树快车",
            blue_lineage=[BlueSlot(stat="power", stars=3), BlueSlot(stat="power", stars=3), BlueSlot(stat="speed", stars=3)],
            white_factors=[WhiteFactor(name="顺时针○", stars=3)],
        )
        invalid_8 = ParentAsset(
            name="未满9蓝",
            blue_lineage=[BlueSlot(stat="power", stars=3), BlueSlot(stat="power", stars=2), BlueSlot(stat="power", stars=3)],
        )
        ranked = rank_parents([invalid_8, valid_6pow, valid_9pow], preferred_blue="power", wanted_whites=["顺时针○"])
        self.assertEqual([p.name for p, _ in ranked], ["星云天空", "大树快车"])
        self.assertEqual(ranked[0][1]["matched_white_count"], 1)  # Duplicate across generations counted once

    def test_evaluate_actions_respects_failure_and_milestones(self) -> None:
        race = RaceCondition(id="h1400", name="阪神1400", course="阪神", meters=1400, surface="turf")
        plan = RacePlan(
            id="m",
            title="t",
            character="真机伶",
            race=race,
            targets={"speed": 1600, "stamina": 700, "power": 1200, "guts": 1000, "wisdom": 1100},
            milestones=[TrainingMilestone(stat="stamina", target=350, from_turn=20, before_turn=34, bonus=3.5)],
        )
        state = CareerState(turn=25, stats={"speed": 600, "stamina": 240, "power": 500, "guts": 400, "wisdom": 450}, energy=75, mood=3)
        opts = [
            TrainingOption("speed", "速度训练", gains={"speed": 30}, failure=22),  # exceeds max_failure=15
            TrainingOption("stamina", "耐力训练", gains={"stamina": 24}, failure=0),
            TrainingOption("power", "力量训练", gains={"power": 24}, failure=0),
        ]
        ranked = evaluate_actions(state, opts, plan, max_failure=15)
        self.assertEqual(ranked[0].option.key, "stamina")
        self.assertLess(ranked[-1].score, 0)  # speed rejected for high failure

    def test_store_crud_legacy_migration_and_jita_export(self) -> None:
        catalog = GameCatalog()
        self.assertGreater(len(catalog.races), 0)
        self.assertGreater(len(catalog.jita_id_to_name), 50)

        with tempfile.TemporaryDirectory() as tmp:
            store = LocalWorkspaceStore(root=Path(tmp))
            acc = store.save_account(AccountBox(nickname="测试训练员"))
            self.assertEqual(store.load_account().nickname, acc.nickname)

            imported = store.migrate_legacy_profiles()
            self.assertGreaterEqual(len(imported), 1)
            plans = store.list_plans()
            self.assertGreaterEqual(len(plans), 1)

            # Test isolated Jita bridge export
            plan = plans[0]
            plan.skill_policy.core = ["顺时针○"]
            plan.skill_policy.fallback = []
            plan.skill_policy.extra = ["顺时针○"]  # Duplicate in lower tier must not downgrade core!
            priorities, enabled, missing = build_jita_priority_map(plan, catalog)
            self.assertEqual(priorities[catalog.jita_id_for("顺时针○")], "1")
            self.assertEqual(len(enabled), 1)
            self.assertEqual(missing, [])

            base_rows = [{"info": "BaseSlot", "data": {"uiData": {"技能优先级": {"200012": "0"}}}}]
            exported = export_jita_preset_copy(base_rows, 0, plan, catalog, Path(tmp) / "exports")
            self.assertTrue(Path(exported["export_path"]).exists())
            self.assertEqual(exported["enabled_count"], 1)


if __name__ == "__main__":
    unittest.main()
