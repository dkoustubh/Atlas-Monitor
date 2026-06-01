from datetime import datetime
from sqlalchemy import Column, Integer, String, Float, DateTime, Boolean, ForeignKey
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()

class Device(Base):
    __tablename__ = 'devices'
    
    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    ip = Column(String(45), nullable=True, unique=True)
    status = Column(String(20), default="OFFLINE") # ONLINE, IDLE, OFFLINE
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class DeviceMetric(Base):
    __tablename__ = 'device_metrics'
    
    id = Column(Integer, primary_key=True)
    device_id = Column(Integer, ForeignKey('devices.id'), nullable=False)
    cpu_util = Column(Float, nullable=False)
    ram_util = Column(Float, nullable=False)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)

class TokenUsage(Base):
    __tablename__ = 'token_usage'
    
    id = Column(Integer, primary_key=True)
    device_id = Column(Integer, ForeignKey('devices.id'), nullable=True)
    user_name = Column(String(100), nullable=False)
    model_name = Column(String(100), nullable=False)
    prompt_tokens = Column(Integer, nullable=False)
    completion_tokens = Column(Integer, nullable=False)
    total_tokens = Column(Integer, nullable=False)
    tok_sec = Column(Float, nullable=False)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)

class ModelUsage(Base):
    __tablename__ = 'model_usage'
    
    id = Column(Integer, primary_key=True)
    model_name = Column(String(100), nullable=False, unique=True)
    tokens_today = Column(Integer, default=0)
    avg_tok_sec = Column(Float, default=0.0)
    vram_usage = Column(Float, default=0.0) # in GB
    timestamp = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class Alert(Base):
    __tablename__ = 'alerts'
    
    id = Column(Integer, primary_key=True)
    level = Column(String(20), nullable=False) # WARNING, CRITICAL
    message = Column(String(255), nullable=False)
    status = Column(String(20), default="ACTIVE") # ACTIVE, RESOLVED
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)

class Session(Base):
    __tablename__ = 'sessions'
    
    id = Column(Integer, primary_key=True)
    session_id = Column(String(100), nullable=False, unique=True)
    user_name = Column(String(100), nullable=False)
    model_name = Column(String(100), nullable=False)
    active = Column(Boolean, default=True)
    start_time = Column(DateTime, default=datetime.utcnow)
    end_time = Column(DateTime, nullable=True)

class NetworkMetric(Base):
    __tablename__ = 'network_metrics'
    
    id = Column(Integer, primary_key=True)
    device_id = Column(Integer, ForeignKey('devices.id'), nullable=False)
    upload_speed = Column(Float, nullable=False) # in MB/s
    download_speed = Column(Float, nullable=False) # in MB/s
    latency = Column(Float, nullable=False) # in ms
    packet_loss = Column(Float, default=0.0)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)

class GPUMetric(Base):
    __tablename__ = 'gpu_metrics'
    
    id = Column(Integer, primary_key=True)
    device_id = Column(Integer, ForeignKey('devices.id'), nullable=False)
    gpu_util = Column(Float, nullable=False)
    vram_util = Column(Float, nullable=False)
    temp = Column(Float, nullable=False) # in C
    power = Column(Float, nullable=False) # in W
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)

class DailySummary(Base):
    __tablename__ = 'daily_summary'
    
    id = Column(Integer, primary_key=True)
    date = Column(DateTime, nullable=False, index=True)
    total_tokens = Column(Integer, default=0)
    active_users = Column(Integer, default=0)
    avg_gpu_util = Column(Float, default=0.0)

class WeeklySummary(Base):
    __tablename__ = 'weekly_summary'
    
    id = Column(Integer, primary_key=True)
    start_date = Column(DateTime, nullable=False, index=True)
    total_tokens = Column(Integer, default=0)

class MonthlySummary(Base):
    __tablename__ = 'monthly_summary'
    
    id = Column(Integer, primary_key=True)
    month_start = Column(DateTime, nullable=False, index=True)
    total_tokens = Column(Integer, default=0)

class GatewayRequest(Base):
    __tablename__ = 'gateway_requests'
    
    id = Column(Integer, primary_key=True)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)
    source_ip = Column(String(45), nullable=False)
    mapped_user = Column(String(100), nullable=False)
    hostname = Column(String(100), nullable=True)
    model_name = Column(String(100), nullable=False)
    prompt_tokens = Column(Integer, default=0)
    completion_tokens = Column(Integer, default=0)
    total_tokens = Column(Integer, default=0)
    tok_per_sec = Column(Float, default=0.0)
    response_time = Column(Float, default=0.0)
    request_duration = Column(Float, default=0.0)
    context_length = Column(Integer, default=0)
