import os
import asyncio
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
from server.models import Base

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    DATABASE_URL = "sqlite+aiosqlite:///atlas.db"

engine = None
AsyncSessionLocal = None

def setup_engine(db_url):
    global engine, AsyncSessionLocal
    if "sqlite" in db_url:
        engine = create_async_engine(db_url, echo=False)
    else:
        engine = create_async_engine(db_url, echo=False, pool_pre_ping=True)
    
    AsyncSessionLocal = sessionmaker(
        engine, 
        class_=AsyncSession, 
        expire_on_commit=False
    )

setup_engine(DATABASE_URL)

async def get_db():
    async with AsyncSessionLocal() as session:
        yield session

async def init_db():
    global DATABASE_URL
    """Initializes the database, creating tables and setting up hypertables if TimescaleDB is available."""
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    except Exception as e:
        if "sqlite" not in DATABASE_URL:
            print(f"PostgreSQL connection failed: {e}. Falling back to local SQLite atlas.db...")
            DATABASE_URL = "sqlite+aiosqlite:///atlas.db"
            setup_engine(DATABASE_URL)
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
        else:
            raise e
            
    if "sqlite" in DATABASE_URL:
        print("Running with SQLite. Skipping TimescaleDB checks.")
        return

    time_series_tables = [
        "device_metrics",
        "token_usage",
        "network_metrics",
        "gpu_metrics",
        "gateway_requests"
    ]
    
    async with AsyncSessionLocal() as session:
        try:
            result = await session.execute("SELECT extname FROM pg_extension WHERE extname = 'timescaledb';")
            has_timescale = result.scalar() is not None
            
            if has_timescale:
                for table in time_series_tables:
                    try:
                        check_query = f"SELECT * FROM timescaledb_information.hypertables WHERE hypertable_name = '{table}';"
                        is_hyper = (await session.execute(check_query)).first()
                        if not is_hyper:
                            await session.execute(f"SELECT create_hypertable('{table}', 'timestamp');")
                            await session.commit()
                            print(f"Created TimescaleDB hypertable for {table}")
                    except Exception as ex:
                        await session.rollback()
                        print(f"Failed to create hypertable for {table}: {ex}")
            else:
                print("TimescaleDB extension not found. Running with standard PostgreSQL tables.")
        except Exception as e:
            print(f"Error checking TimescaleDB availability: {e}. Falling back to standard PostgreSQL tables.")
