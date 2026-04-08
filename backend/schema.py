from pydantic import BaseModel, Field
from typing import Optional, Union, List

# Every monetary field is either a number or the string "-"
F = Optional[Union[float, str]]


class Meta(BaseModel):
    amc_name_normalized: str
    extracted_at: str
    source_pdf: str
    unit_note: str
    extraction_confidence: str          # "high" | "medium" | "low"
    missing_fields: List[str] = []


class NavHints(BaseModel):
    balance_sheet: Optional[str] = None
    profit_loss: Optional[str] = None
    notes_financials: Optional[str] = None
    employee_costs: Optional[str] = None
    other_expenses: Optional[str] = None
    foreign_exchange: Optional[str] = None
    auditor_report: Optional[str] = None
    scheme_accounts: Optional[str] = None
    scheme_portfolio: Optional[str] = None
    aaum_table: Optional[str] = None
    employee_count: Optional[str] = None
    branch_count: Optional[str] = None


class AmcFinancials(BaseModel):
    mutual_fund_name: F = None
    year: F = None
    standalone_consolidated: Optional[str] = None
    aaum_crores: F = None
    share_capital: F = None
    reserve_surplus: F = None
    net_worth: F = None                 # [DERIVED]
    avg_investment: F = None
    management_fees_mf: F = None
    fees_aif_venture: F = None
    fees_pms: F = None
    advisory_fees: F = None
    income_other_services: F = None
    other_income: F = None
    exceptional_income: F = None
    total_income: F = None              # [DERIVED]
    operating_income: F = None          # [DERIVED]
    income_other_than_mf: F = None      # [DERIVED]
    employee_cost: F = None             # [DERIVED]
    finance_cost: F = None
    fees_and_commission: F = None
    depreciation_amortization: F = None
    other_expenses_total: F = None      # [DERIVED]
    total_exp: F = None                 # [DERIVED]
    pbt: F = None                       # [DERIVED]
    tax: F = None
    pat: F = None                       # [DERIVED]
    operating_profit: F = None          # [DERIVED]
    auditor: Optional[str] = None
    foreign_earnings: F = None
    foreign_expenses: F = None
    salaries_wages: F = None
    pf_gratuity: F = None
    share_based_payment: F = None
    staff_welfare: F = None
    no_of_employees: F = None
    marketing: F = None
    outsource: F = None
    legal_prof: F = None
    it: F = None
    csr: F = None
    admin: F = None
    rent: F = None
    training: F = None
    insurance: F = None
    audit_fees: F = None
    membership_subscription: F = None
    others: F = None
    no_of_branches: F = None


class SchemeFinancial(BaseModel):
    fund_house: Optional[str] = None
    scheme_name: Optional[str] = None
    year: F = None
    category: Optional[str] = None
    short_category: Optional[str] = None
    mgmt_fees: F = None
    gst: F = None
    rnt: F = None
    custodial: F = None
    trustee_fee: F = None
    brokerage: F = None
    marketing_exp: F = None
    audit_fees_scheme: F = None
    iap: F = None
    transaction_cost: F = None
    other_exp: F = None
    less_recovered_from_amc: F = None
    total_exp_scheme: F = None
    cl_aum: F = None
    aaum_scheme: F = None
    ter_regular: F = None
    ter_direct: F = None
    man_fee_pct_regular: F = None
    man_fee_pct_direct: F = None
    reg_return: F = None
    dir_return: F = None


class ExtractionResult(BaseModel):
    meta: Meta = Field(alias="_meta")
    nav_hints: NavHints = Field(alias="_nav_hints")
    amc_financials: AmcFinancials
    scheme_financials: List[SchemeFinancial] = []

    class Config:
        populate_by_name = True
