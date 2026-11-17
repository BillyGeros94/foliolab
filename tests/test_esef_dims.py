import json

import pandas as pd

from pipeline.esef_dims import own_statements

SEP = json.dumps({"ifrs-full:ConsolidatedAndSeparateFinancialStatementsAxis": "ifrs-full:SeparateMember"})
REL = json.dumps({"ifrs-full:CategoriesOfRelatedPartiesAxis": "ifrs-full:ParentMember"})


def test_separate_only_report_is_the_companys_statements():
    f = pd.DataFrame({"concept": ["ifrs-full:Assets"] * 20, "dimensions": [SEP] * 20})
    assert (own_statements(f).dimensions == "").all()


def test_separate_facts_stay_dimensional_next_to_consolidated_ones():
    f = pd.DataFrame({"concept": ["ifrs-full:Assets"] * 4, "dimensions": ["", "", SEP, ""]})
    assert own_statements(f).dimensions.tolist() == ["", "", SEP, ""]


def test_reviewed_filer_slip_is_ignored_only_for_that_company():
    d = pd.DataFrame([("L1", "ifrs-full:CategoriesOfRelatedPartiesAxis", "ifrs-full:ParentMember")], columns=["lei", "axis", "member"])
    f = pd.DataFrame({"concept": ["ifrs-full:Revenue"] * 2, "dimensions": [REL, ""]})
    assert own_statements(f, "L1", d).dimensions.tolist() == ["", ""]
    assert own_statements(f, "L2", d).dimensions.tolist() == [REL, ""]


def test_balance_sheet_only_default():
    # Quest Holdings: the continuing-and-discontinued aggregate is the total on the balance sheet only
    ax = '{"ifrs-full:ContinuingAndDiscontinuedOperationsAxis": "ifrs-full:AggregateContinuingAndDiscontinuedOperationsMember"}'
    facts = pd.DataFrame({"concept": ["ifrs-full:Equity", "ifrs-full:AdministrativeExpense"],
                          "period_type": ["instant", "duration"], "dimensions": [ax, ax]})
    d = pd.DataFrame([{"lei": "Q", "axis": "ifrs-full:ContinuingAndDiscontinuedOperationsAxis",
                       "member": "ifrs-full:AggregateContinuingAndDiscontinuedOperationsMember", "instants_only": "yes"}])
    out = own_statements(facts, "Q", d)
    assert list(out.dimensions) == ["", ax]
