"""Effective access resolution for the portal's role model.

Roles: superadmin > hr_admin / per-module admins. Module access flags hide
tiles and block routes. Legacy rule: employees with is_admin=True and NO
employee_access row act as superadmin (so existing admins keep working
until granular roles are assigned via the employee screen).

Note: employees.is_admin is kept in sync as (superadmin OR kpi_admin)
because the existing KPI admin routes check it directly.
"""
from dataclasses import dataclass

from sqlalchemy.orm import Session

from .models import Employee, EmployeeAccess


@dataclass
class Access:
    superadmin: bool = False
    hr_admin: bool = False
    kpi_admin: bool = False
    expense_admin: bool = False
    ehs_admin: bool = False
    gatepass_admin: bool = False
    plant_admin: bool = False
    project_ops_admin: bool = False
    maint_admin: bool = False
    pw_verifier: bool = False
    pw_approver: bool = False
    kpi_access: bool = True
    expense_access: bool = True
    ehs_access: bool = True

    @property
    def any_admin(self) -> bool:
        return (self.superadmin or self.hr_admin or self.kpi_admin
                or self.expense_admin or self.ehs_admin or self.gatepass_admin
                or self.plant_admin or self.project_ops_admin or self.maint_admin)

    @property
    def can_manage_employees(self) -> bool:
        return self.superadmin or self.hr_admin

    @property
    def can_admin_expense(self) -> bool:
        return self.superadmin or self.hr_admin or self.expense_admin

    @property
    def can_admin_ehs(self) -> bool:
        return self.superadmin or self.ehs_admin

    @property
    def can_admin_kpi(self) -> bool:
        return self.superadmin or self.kpi_admin

    @property
    def can_admin_gatepass(self) -> bool:
        # HR keeps it because chasing unreturned passes is an HR job; the
        # dedicated flag lets someone run gatepass WITHOUT the rest of HR.
        return self.superadmin or self.hr_admin or self.gatepass_admin

    @property
    def can_admin_plant(self) -> bool:
        # Plant-team attendance. superadmin implies it; the flag lets the plant
        # team run it without any other admin rights.
        return self.superadmin or self.plant_admin

    @property
    def can_admin_project_ops(self) -> bool:
        return self.superadmin or self.project_ops_admin

    @property
    def can_verify_pay(self) -> bool:
        # Projects team verifies the weekly wage run. Project-ops admin and
        # superadmin can always verify; the dedicated flag lets a verifier do
        # it without the rest of project-ops admin.
        return self.superadmin or self.project_ops_admin or self.pw_verifier

    @property
    def can_approve_pay(self) -> bool:
        # Management approves the verified run, which releases the email to
        # accounts. superadmin always; the flag grants it on its own.
        return self.superadmin or self.pw_approver

    @property
    def can_admin_maint(self) -> bool:
        # Maintenance (CMMS) module. superadmin implies it; the flag lets the
        # maintenance team run it without any other admin rights.
        return self.superadmin or self.maint_admin


def get_access(db: Session, user: Employee) -> Access:
    row = db.query(EmployeeAccess).filter(EmployeeAccess.employee_id == user.id).first()
    if row is None:
        # Legacy fallback: is_admin => superadmin
        return Access(superadmin=bool(user.is_admin))
    return Access(
        superadmin=row.is_superadmin,
        hr_admin=row.is_hr_admin,
        kpi_admin=row.kpi_admin,
        expense_admin=row.expense_admin,
        ehs_admin=row.ehs_admin,
        gatepass_admin=row.gatepass_admin,
        plant_admin=getattr(row, 'plant_admin', False),
        project_ops_admin=getattr(row, 'project_ops_admin', False),
        maint_admin=getattr(row, 'maint_admin', False),
        pw_verifier=getattr(row, 'pw_verifier', False),
        pw_approver=getattr(row, 'pw_approver', False),
        kpi_access=row.kpi_access,
        expense_access=row.expense_access,
        ehs_access=row.ehs_access,
    )
