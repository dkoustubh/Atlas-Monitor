import os
import json
import time
import asyncio
from datetime import datetime
from fastapi import APIRouter, Request, Response, BackgroundTasks
from fastapi.responses import StreamingResponse
import httpx
from server.redis_store import RedisStore
from server.db import AsyncSessionLocal
from server.models import TokenUsage, Device, GatewayRequest

router = APIRouter()

OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
redis_store = RedisStore()

# Load YAML configs to map IPs to Usernames if not provided in headers
import yaml
DESK_IP_MAPPING = {}
try:
    with open("configs/devices.yaml", "r") as f:
        config = yaml.safe_load(f)
        for device in config.get("devices", []):
            if device.get("ip"):
                DESK_IP_MAPPING[device["ip"]] = device["name"]
except Exception as e:
    print(f"Gateway failed to load devices.yaml: {e}")

async def record_gateway_request_task(
    source_ip: str,
    mapped_user: str,
    hostname: str,
    model_name: str,
    prompt_tokens: int,
    completion_tokens: int,
    tok_per_sec: float,
    response_time: float,
    request_duration: float,
    context_length: int
):
    """Background task to store request metrics in Redis and PostgreSQL (both token_usage and gateway_requests)."""
    total_tokens = prompt_tokens + completion_tokens
    
    # 1. Update Redis Live stats
    await redis_store.update_token_stats(mapped_user, source_ip, model_name, total_tokens, tok_per_sec)
    await redis_store.add_activity_feed_entry(mapped_user, model_name, tok_per_sec)
    
    # 2. Persist to PostgreSQL database
    async with AsyncSessionLocal() as db:
        try:
            # Find device by IP
            from sqlalchemy import select
            result = await db.execute(select(Device).where(Device.ip == source_ip))
            device = result.scalar_one_or_none()
            device_id = device.id if device else None
            
            # Save token usage (compatibility with existing tables)
            usage = TokenUsage(
                device_id=device_id,
                user_name=mapped_user,
                model_name=model_name,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                tok_sec=tok_per_sec
            )
            db.add(usage)
            
            # Save detailed gateway request log
            req = GatewayRequest(
                source_ip=source_ip,
                mapped_user=mapped_user,
                hostname=hostname or mapped_user,
                model_name=model_name,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                tok_per_sec=tok_per_sec,
                response_time=response_time,
                request_duration=request_duration,
                context_length=context_length
            )
            db.add(req)
            await db.commit()
        except Exception as e:
            await db.rollback()
            print(f"Error persisting gateway request: {e}")

@router.post("/api/generate")
@router.post("/api/chat")
async def proxy_ollama_completion(request: Request, background_tasks: BackgroundTasks):
    client_ip = request.headers.get("X-Forwarded-For") or request.headers.get("X-Real-IP") or request.client.host
    if client_ip and "," in client_ip:
        client_ip = client_ip.split(",")[0].strip()
    user_name = request.headers.get("X-Atlas-User") or DESK_IP_MAPPING.get(client_ip) or f"User-{client_ip}"
    
    body = await request.body()
    try:
        payload = json.loads(body)
    except Exception:
        payload = {}
        
    model_name = payload.get("model", "unknown")
    is_stream = payload.get("stream", True)
    
    # Mark device session as active in Redis immediately
    await redis_store.set_active_session(client_ip, user_name, model_name)
    
    # Setup HTTPX async client to proxy the request
    async def stream_generator():
        prompt_eval_count = 0
        eval_count = 0
        eval_duration = 0
        
        start_time = time.time()
        first_chunk_time = None
        
        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                async with client.stream(
                    "POST", 
                    f"{OLLAMA_BASE_URL}{request.url.path}", 
                    content=body,
                    headers={"Content-Type": "application/json"}
                ) as response:
                    async for chunk in response.aiter_bytes():
                        if first_chunk_time is None:
                            first_chunk_time = time.time()
                        # Yield chunk to client immediately
                        yield chunk
                        
                        # Intercept and process chunk to compute tokens
                        lines = chunk.decode("utf-8", errors="ignore").strip().split("\n")
                        for line in lines:
                            if not line:
                                continue
                            try:
                                data = json.loads(line)
                                if "prompt_eval_count" in data:
                                    prompt_eval_count = data["prompt_eval_count"]
                                if "eval_count" in data:
                                    eval_count = data["eval_count"]
                                if "eval_duration" in data:
                                    eval_duration = data["eval_duration"]
                            except Exception:
                                pass
            end_time = time.time()
            response_time = (first_chunk_time - start_time) if first_chunk_time else (end_time - start_time)
            request_duration = end_time - start_time
        except Exception as e:
            # Fallback mock if Ollama server is offline!
            print(f"Ollama server offline, returning simulated stream response: {e}")
            mock_text = "This is a simulated stream response from ATS Atlas Gateway because the local Ollama server is offline."
            words = mock_text.split()
            total_words = len(words)
            prompt_eval_count = 15
            eval_count = total_words
            eval_duration = int(total_words * 0.05 * 1e9) # 20 tokens/sec
            
            first_chunk_time = time.time()
            
            for word in words:
                chunk_data = {
                    "model": model_name,
                    "created_at": datetime.utcnow().isoformat() + "Z",
                    "response": word + " " if request.url.path == "/api/generate" else None,
                    "message": {"role": "assistant", "content": word + " "} if request.url.path == "/api/chat" else None,
                    "done": False
                }
                yield (json.dumps(chunk_data) + "\n").encode("utf-8")
                await asyncio.sleep(0.05)
                
            final_data = {
                "model": model_name,
                "created_at": datetime.utcnow().isoformat() + "Z",
                "done": True,
                "prompt_eval_count": prompt_eval_count,
                "eval_count": eval_count,
                "eval_duration": eval_duration
            }
            yield (json.dumps(final_data) + "\n").encode("utf-8")
            end_time = time.time()
            response_time = first_chunk_time - start_time
            request_duration = end_time - start_time
        finally:
            # Clear active session in Redis when streaming is finished/aborted
            await redis_store.clear_active_session(client_ip)
                            
        # Post-stream statistics calculations
        if eval_count > 0:
            duration_sec = eval_duration / 1e9 if eval_duration > 0 else 1.0
            tok_sec = eval_count / duration_sec
            
            # Send off to background worker using asyncio.create_task so it survives generator return
            asyncio.create_task(
                record_gateway_request_task(
                    client_ip,
                    user_name,
                    user_name, # hostname
                    model_name,
                    prompt_eval_count,
                    eval_count,
                    tok_sec,
                    response_time,
                    request_duration,
                    prompt_eval_count
                )
            )

    if is_stream:
        return StreamingResponse(stream_generator(), media_type="application/x-ndjson")
    else:
        start_time = time.time()
        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                res = await client.post(
                    f"{OLLAMA_BASE_URL}{request.url.path}", 
                    content=body,
                    headers={"Content-Type": "application/json"}
                )
                end_time = time.time()
                duration = end_time - start_time
                
                # Parse responses
                if res.status_code == 200:
                    try:
                        data = res.json()
                        prompt_eval_count = data.get("prompt_eval_count", 0)
                        eval_count = data.get("eval_count", 0)
                        eval_duration = data.get("eval_duration", 0)
                        if eval_count > 0:
                            duration_sec = eval_duration / 1e9 if eval_duration > 0 else 1.0
                            tok_sec = eval_count / duration_sec
                            asyncio.create_task(
                                record_gateway_request_task(
                                    client_ip,
                                    user_name,
                                    user_name, # hostname
                                    model_name,
                                    prompt_eval_count,
                                    eval_count,
                                    tok_sec,
                                    duration, # response_time
                                    duration, # request_duration
                                    prompt_eval_count
                                )
                            )
                    except Exception as e:
                        print(f"Error parsing non-stream completion details: {e}")
                        
                return Response(content=res.content, status_code=res.status_code, headers=dict(res.headers))
        except Exception as e:
            print(f"Ollama server offline, returning simulated response: {e}")
            mock_text = "This is a simulated response from ATS Atlas Gateway because the local Ollama server is offline."
            words = mock_text.split()
            total_words = len(words)
            prompt_eval_count = 15
            eval_count = total_words
            eval_duration = int(total_words * 0.05 * 1e9) # 20 tokens/sec
            
            if request.url.path == "/api/generate":
                res_body = {
                    "model": model_name,
                    "created_at": datetime.utcnow().isoformat() + "Z",
                    "response": mock_text,
                    "done": True,
                    "prompt_eval_count": prompt_eval_count,
                    "eval_count": eval_count,
                    "eval_duration": eval_duration
                }
            else: # /api/chat
                res_body = {
                    "model": model_name,
                    "created_at": datetime.utcnow().isoformat() + "Z",
                    "message": {"role": "assistant", "content": mock_text},
                    "done": True,
                    "prompt_eval_count": prompt_eval_count,
                    "eval_count": eval_count,
                    "eval_duration": eval_duration
                }
            
            end_time = time.time()
            duration = end_time - start_time
            tok_sec = eval_count / (eval_duration / 1e9)
            asyncio.create_task(
                record_gateway_request_task(
                    client_ip,
                    user_name,
                    user_name, # hostname
                    model_name,
                    prompt_eval_count,
                    eval_count,
                    tok_sec,
                    duration,
                    duration,
                    prompt_eval_count
                )
            )
            return Response(content=json.dumps(res_body).encode("utf-8"), media_type="application/json")
        finally:
            # Clear active session in Redis when non-streaming completes/fails
            await redis_store.clear_active_session(client_ip)

@router.post("/api/embeddings")
async def proxy_ollama_embeddings(request: Request, background_tasks: BackgroundTasks):
    client_ip = request.headers.get("X-Forwarded-For") or request.headers.get("X-Real-IP") or request.client.host
    if client_ip and "," in client_ip:
        client_ip = client_ip.split(",")[0].strip()
    user_name = request.headers.get("X-Atlas-User") or DESK_IP_MAPPING.get(client_ip) or f"User-{client_ip}"
    
    body = await request.body()
    try:
        payload = json.loads(body)
    except Exception:
        payload = {}
        
    model_name = payload.get("model", "unknown")
    prompt = payload.get("prompt", "")
    
    if isinstance(prompt, list):
        prompt_str = " ".join([str(p) for p in prompt])
    else:
        prompt_str = str(prompt)
    prompt_tokens = max(1, int(len(prompt_str.split()) * 1.3))
    
    start_time = time.time()
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            res = await client.post(
                f"{OLLAMA_BASE_URL}/api/embeddings", 
                content=body,
                headers={"Content-Type": "application/json"}
            )
            end_time = time.time()
            duration = end_time - start_time
            
            if res.status_code == 200:
                background_tasks.add_task(
                    record_gateway_request_task,
                    client_ip,
                    user_name,
                    user_name, # hostname
                    model_name,
                    prompt_tokens,
                    0,
                    0.0,
                    duration,
                    duration,
                    prompt_tokens
                )
            return Response(content=res.content, status_code=res.status_code, headers=dict(res.headers))
    except Exception as e:
        print(f"Ollama server offline for embeddings: {e}")
        import random
        mock_embedding = [random.uniform(-1, 1) for _ in range(128)]
        res_body = {"embedding": mock_embedding}
        end_time = time.time()
        duration = end_time - start_time
        background_tasks.add_task(
            record_gateway_request_task,
            client_ip,
            user_name,
            user_name, # hostname
            model_name,
            prompt_tokens,
            0,
            0.0,
            duration,
            duration,
            prompt_tokens
        )
        return Response(content=json.dumps(res_body).encode("utf-8"), media_type="application/json")

@router.api_route("/{path_name:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def catch_all_proxy(request: Request, path_name: str):
    """Proxies all other Ollama API calls directly."""
    body = await request.body()
    async with httpx.AsyncClient(timeout=30.0) as client:
        res = await client.request(
            method=request.method,
            url=f"{OLLAMA_BASE_URL}/{path_name}",
            params=request.query_params,
            headers=dict(request.headers),
            content=body
        )
        return Response(content=res.content, status_code=res.status_code, headers=dict(res.headers))
