from sqlalchemy import Column, Integer, String, DateTime
import datetime
import secrets
from auth.db import Base


class LoginInfo(Base):
    __tablename__ = "login_info"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=True)
    ipaddress = Column(String(50), nullable=True)
    browser = Column(String(100), nullable=True)
    device = Column(String(100), nullable=True)
    token = Column(String(500), nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.now)
    updated_at = Column(DateTime, default=datetime.datetime.now, onupdate=datetime.datetime.now)
    is_active = Column(Integer, default=1)

    def generate_token(self):
        
        self.token = secrets.token_hex(32)
        return self.token
