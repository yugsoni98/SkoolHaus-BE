from app.core.db.repository import TenantRepository
from app.modules.platform.models import Organisation, School


class SchoolRepository(TenantRepository[School]):
    model = School


class OrganisationRepository(TenantRepository[Organisation]):
    model = Organisation
    tenant_column = "id"
