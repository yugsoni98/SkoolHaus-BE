"""
Auth module models.
"""

import datetime
import secrets
from sqlalchemy import Column, Integer, String, DateTime
from core.database import Base
from core.base_models import TimestampMixin


class LoginInfo(TimestampMixin, Base):
    """
    Audit trail for user login sessions.
    Used for logout (token invalidation record) and last-login tracking.
    JWT tokens are validated without querying this table on every request.
    """
    __tablename__ = "login_info"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=True)
    ipaddress = Column(String(50), nullable=True)
    browser = Column(String(100), nullable=True)
    device = Column(String(100), nullable=True)
    # Stores opaque session ref (not the JWT itself)
    token = Column(String(500), nullable=True)
    is_active = Column(Integer, default=1)

    def generate_token(self):
        self.token = secrets.token_hex(32)
        return self.token
