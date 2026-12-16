from types import SimpleNamespace
import unittest

from parameters import options


def board(a=60, b=60, tower=True):
    return SimpleNamespace(tiles=[SimpleNamespace(tile_id=-10)] * a + [SimpleNamespace(tile_id=-11)] * b,
                           towers=(1,) if tower else ())


class LegacySearch(unittest.TestCase):
    def test_quick_v1_order_and_entropy(self):
        actual = options(board(), {"seed_max": 3}, 7654321)
        self.assertEqual(list(map(str, actual)), (
            "5|0|100|5 19|1|100|19 12|0|100|12 13|0|100|15 15|3|100|8 16|0|100|13 "
            "19|3|100|19 8|1|100|13 15|2|100|10 13|3|100|8 5|3|100|13 10|3|100|13").split())

    def test_zero_placeholder_and_invalid_groups(self):
        self.assertTrue(all(p.b_kinds == 0 for p in options(board(b=0), {}, 42)))
        with self.assertRaises(ValueError):
            options(board(a=5), {}, 42)

from parameters import SearchPlan
from scenario_inputs import Parameters
from forecast_run import goals_for, select


class PlanTest(unittest.TestCase):
    def test_domain_and_adaptation(self):
        for mode, budget in (("quick",12),("smart",64),("deep",224)):
            plan = SearchPlan(board(),dict(a_mode="range",a_kinds_min=8,a_kinds_max=19,
                               b_mode="range",b_kinds_min=2,b_kinds_max=6),31,mode=mode)
            self.assertEqual(plan.total,1920)
            p = plan.explore()
            result = p + plan.follow(p,p)
            self.assertEqual(len(result),budget)
            self.assertEqual(len(set(result)),budget)
            self.assertEqual(plan.explore(),p)
            self.assertTrue(all(8<=t.a_kinds<=19 and 2<=t.b_kinds<=6 and t.luck==100 for t in result))

    def test_no_tower_luck_and_exhaustion(self):
        plan = SearchPlan(board(6,0,False),dict(a_mode="auto",b_mode="auto",seed_max=2,
                         luck_min=90,luck_max=120),42,mode="smart")
        self.assertEqual((plan.total,plan.unique),(186,6))
        self.assertEqual(len(set(plan.explore())),6)
        self.assertTrue(all(p.luck==100 and not p.b_kinds for p in plan.explore()))

    def test_inheritance_and_no_clamps(self):
        orig = Parameters(12,5,111,12)
        cfg = {k+"_mode":"inherit" for k in ["a","b","seed","luck"]}
        self.assertEqual(SearchPlan(board(),cfg,5,orig).explore(),[orig])
        for bad in (cfg,dict(a_mode="range",a_min=2),dict(a_mode="fixed",a_kinds_value=20),
                    dict(seed_mode="fixed",seed_value=32),dict(a_mode="fixed",a_kinds_value=3)):
            with self.assertRaises(ValueError):
                SearchPlan(board(6),bad,4)

    def test_goals(self):
        g = goals_for(dict(target_value=450,target_max=550,auxiliary_targets={"naked_win_rate":[30,35]}))
        r = select([(480,dict(parameters="x",mean_cost=480,naked_win_rate=.26)),
                    (570,dict(parameters="y",mean_cost=520,naked_win_rate=.31))],"mean_cost",500,g)
        self.assertEqual((r["parameters"],r["target_delta"],r["meets_targets"]),("y",0,True))
        for bad in [dict(target_value=True),dict(target_value=5,target_max=2),
                    dict(target_value=3,auxiliary_targets={"naked_win_rate":[10,101]})]:
            with self.assertRaises(ValueError):
                goals_for(bad)

    def test_no_luck_or_seed_rewrite_on_inherit(self):
        old = Parameters(11, 120, 600, 4)
        ranges = {name+"_mode":"inherit" for name in ("a","b","seed","luck")}
        plan = SearchPlan(board(66,0,False),ranges,999,old)
        self.assertEqual(plan.explore(),[old])
        self.assertEqual(plan.total,1)

    def test_target_seconds_and_percent_domain(self):
        payload = dict(target_metric="mean_duration_seconds", target_value=180, target_max=240,
                       auxiliary_targets={"naked_win_rate":[30,35]})
        goals = goals_for(payload)
        self.assertEqual(goals,{"mean_duration_seconds":(180,240),"naked_win_rate":(.3,.35)})
        def option(n,sec,win):
            return (n,dict(parameters=str(n), mean_duration_seconds=sec,naked_win_rate=win))
        row = select([option(1,175,.35),option(2,201,.26),option(3,240,.3)],"mean_duration_seconds",210,goals)
        self.assertEqual((row["parameters"],row["target_delta"]),("3",0))
        self.assertEqual(row["alternatives"][-1]["target_delta"],-5)
        self.assertTrue(row["meets_targets"])

    def test_no_unknown_or_ambiguous_search_fields(self):
        for fields in [dict(a_mode="auto",a_min=3),dict(b_mode="range",b_kinds_min=2),
                       dict(seed_mode="fixed",seed_min=1),dict(lucky_min=10),
                       dict(luck_mode="auto",luck_max=105), dict(a_mode="range",a_kinds_min=2,a_kinds_max=1)]:
            with self.subTest(fields=fields),self.assertRaises(ValueError):
                SearchPlan(board(),fields,0)
        for kwargs in [dict(mode="other"),dict(budget=501),dict(reviews=0),dict(budget=5,reviews=6)]:
            with self.assertRaises(ValueError):
                SearchPlan(board(),{},0,**kwargs)

    def test_exhaustion_and_no_repeats(self):
        for mode in ("quick","smart","deep"):
            for n in (1,2,5,11,45,91,224,500):
                for seed in range(5):
                    plan = SearchPlan(board(9,12),dict(seed_max=4,a_mode="auto",b_mode="auto"),seed,
                                      mode=mode,budget=n)
                    initial = plan.explore()
                    params = initial + plan.follow(initial,initial)
                    self.assertEqual(len(params),min(n,60))
                    self.assertEqual(len(set(params)),len(params))
                    self.assertEqual(plan.units,len(params)+plan.reviews+plan.refine)


class SearchExecution(unittest.TestCase):
    def exercise(self, cancel=False):
        from concurrent.futures import CancelledError
        from unittest.mock import patch
        from scenario_inputs import Entry
        import app
        import forecast_run as forecast
        signal=forecast.Control()
        entry=Entry("demo",1,None,level_index=400,fuuu=1)
        level=board()
        level.sha256="test"
        level.template_id="demo"
        plan=SearchPlan(level,{},19,mode="smart",budget=16,reviews=3)
        seen=[]
        def engine(board,entry,p,count,seed,*args,**kw):
            seen.append((str(p),count,seed))
            if cancel and sum(n==1234 for _,n,_ in seen)==2:
                raise CancelledError
            row=dict(mean_cost=p.a_kinds*100,prediction_model='sample',production_model='sample')
            if "ranking" in kw:
                kw["ranking"]["mean_cost"]=row["mean_cost"]+500
            return row
        engine.search_engine=engine
        model=dict(_config_directory=".",_snapshot={},_goals={"mean_cost":(600,600)},_fixed_seed=True)
        args=([entry],{"demo":level},[plan],1234,"mean_cost",600,model,19,None,{},[])
        jobs={"fake":{"rows":[]}}
        with patch.object(app,"JOBS",jobs),patch.object(forecast,"fingerprint",return_value={}), \
                patch("simulation.build_engine",return_value=engine):
            if cancel:
                with self.assertRaises(CancelledError):
                    app.execute("fake",args,None,signal,0)
            else:
                app.execute("fake",args,None,signal,0)
        return jobs['fake']['rows'][0],seen

    def test_full_review_only_and_independent_random_streams(self):
        row,seen=self.exercise()
        self.assertEqual([x[1] for x in seen], [48]*16+[240]*6+[1234]*3)
        self.assertEqual(len(set(x[2] for x in seen)),3)
        self.assertEqual(len(row["alternatives"]),2)
        for item in [row]+row["alternatives"]:
            self.assertEqual((item["trials"],item["simulation_seed"]),(1234,"19"))
            self.assertEqual(item["mean_cost"],int(item["parameters"].split('|')[0])*100)

    def test_cancel_keeps_only_completed_review(self):
        row,seen=self.exercise(cancel=True)
        self.assertTrue(row["partial_search"])
        self.assertEqual((row["verified_parameters"],row["alternatives"]),(1,[]))
