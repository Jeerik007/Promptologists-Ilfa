import unittest
from datetime import date
from decimal import Decimal as D

from ilfa.economics import ServiceCost, cohort_windows, observed_economics, retention_cohorts, scenario_ltv
from ilfa.model import Service, Visit


def visit(i,day,patient,amount,quantity=1,name="Гигиена"):
    return Visit(i,date.fromisoformat(day),patient,[Service(name,None if amount is None else D(amount),
                                                       None if quantity is None else D(quantity))])


class EconomicsTests(unittest.TestCase):
    def test_windows_are_mature_and_do_not_include_boundary_or_future(self):
        visits=[visit(1,"2026-01-01","A",100),visit(2,"2026-01-30","A",200),
                visit(3,"2026-01-31","A",400),visit(4,"2026-02-01","B",900),
                visit(5,"2026-03-01","A",8000)]
        rows=cohort_windows(visits,date(2026,2,10),horizons=(30,))
        self.assertEqual(rows[0]["n"],1)
        self.assertEqual(rows[0]["mean"],D(300))
        self.assertEqual(rows[0]["return_rate"],1)
        self.assertEqual(rows[1]["n"],0)
        self.assertIsNone(rows[1]["mean"])

    def test_missing_amount_is_not_zero_and_same_day_is_not_return(self):
        visits=[visit(1,"2026-01-01","A",None),visit(2,"2026-01-01","B",0),
                visit(3,"2026-01-01","B",10)]
        row=cohort_windows(visits,date(2026,2,1),horizons=(30,))[0]
        self.assertEqual((row["n"],row["known"],row["mean"],row["returned"]),(2,1,D(10),0))

    def test_zero_month_partial_month_and_daily_denominator(self):
        visits=[visit(1,"2026-01-16","A",160),visit(2,"2026-03-01","A",100),
                visit(3,"2026-03-01","A",200)]
        result=observed_economics(visits,date(2026,3,10))
        jan,feb,mar=result["months"]
        self.assertEqual(jan["days"],16)
        self.assertEqual(jan["revenue_per_calendar_day"],D(10))
        self.assertFalse(jan["complete"])
        self.assertEqual(feb["revenue"],0)
        self.assertEqual(feb["days"],28)
        self.assertEqual(mar["visit_days"],1)
        self.assertEqual(mar["average_day"],D(300))
        self.assertIsNone(mar["daily_index"])
        self.assertEqual(result["revenue"],D(460))

    def test_retention_uses_calendar_months_and_hides_open_month(self):
        visits=[visit(1,"2026-01-31","A",100),visit(2,"2026-02-01","A",100),
                visit(3,"2026-03-01","A",100)]
        row=retention_cohorts(visits,date(2026,3,10))[0]
        self.assertEqual((row["M0"],row["M1"]),(1,1))
        self.assertIsNone(row["M2"])

    def test_unit_costs_quantities_clinician_share_and_overhead(self):
        visits=[visit(1,"2026-01-01","A",1000,quantity=2)]
        costs={"Гигиена":ServiceCost(100,50,0,20,30)}
        result=observed_economics(visits,date(2026,1,31),costs,100,50)
        service=result["services"][0]
        self.assertEqual(service["contribution"],D(500))
        self.assertEqual(service["contribution_per_hour"],D(500))
        self.assertEqual(service["margin"],D("0.5"))
        self.assertEqual(result["months"][0]["operating_result"],D(350))
        self.assertEqual(result["months"][0]["break_even_revenue"],D(300))

    def test_partial_costs_do_not_turn_into_clinic_profit(self):
        visits=[visit(1,"2026-01-01","A",1000),visit(2,"2026-01-02","B",2000,name="Другая")]
        result=observed_economics(visits,date(2026,1,31),{"Гигиена":ServiceCost(0,0,0,0)},0,0)
        self.assertEqual(result["contribution_known"],D(1000))
        self.assertFalse(result["all_costed"])
        self.assertIsNone(result["months"][0]["operating_result"])
        self.assertEqual(result["cost_coverage"],D(1)/3)

    def test_unknown_quantity_and_missing_cost_are_not_assumed_zero(self):
        self.assertIsNone(ServiceCost(0,0,0,0).direct_cost(D(100),None))
        self.assertIsNone(ServiceCost(0,None,0,0).direct_cost(D(100),D(1)))
        for kwargs in ({"materials":-1},{"clinician_pct":101},{"minutes":float("nan")}):
            with self.assertRaises(ValueError): ServiceCost(**kwargs)

    def test_finite_scenario_retention_discount_and_cac(self):
        model=scenario_ltv(1000,2,D("0.5"),3,D("0.4"),0,100)
        self.assertEqual([r["revenue"] for r in model["rows"]],[D(2000),D(1000),D(500)])
        self.assertEqual(model["after_cac"],D(1300))
        self.assertEqual(scenario_ltv(1000,1,0,3,1,0,0)["revenue"],D(1000))
        self.assertEqual(scenario_ltv(1000,1,1,1,1,D("0.25"),0)["contribution_pv"],D(800))
        with self.assertRaises(ValueError): scenario_ltv(1000,1,1.1,3,1,0,0)

    def test_future_visits_do_not_leak_into_any_observed_metric(self):
        result=observed_economics([visit(1,"2026-01-01","A",100),visit(2,"2026-04-01","B",99999)],date(2026,1,31))
        self.assertEqual(result["revenue"],D(100))
        self.assertEqual(result["patient_stats"]["n"],1)


if __name__=="__main__": unittest.main()
