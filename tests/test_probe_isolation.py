import asyncio,threading,time
from pathlib import Path
import anyio,httpx,pytest
from agent_usage_insights import app as candidate

def app(module,tmp_path):
    assets=tmp_path/"assets";assets.mkdir();(assets/"index.html").write_text("Synthetic")
    return module.create_app(usage_source="session-jsonl", database=tmp_path/"synthetic.sqlite3",source_root=tmp_path/"sessions",static_dir=assets)

def test_readiness_health_while_sync_api_pool_is_occupied(tmp_path):
    instance=app(candidate,tmp_path)
    entered=threading.Event();release=threading.Event()
    def blocked(**_):entered.set();release.wait(2);return {"synthetic":True}
    instance.state.usage_service.snapshot=blocked
    async def run():
        limiter=anyio.to_thread.current_default_thread_limiter();previous=limiter.total_tokens;limiter.total_tokens=1
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=instance),base_url="http://127.0.0.1") as c:
            work=asyncio.create_task(c.get("/api/v1/snapshot"))
            try:
                assert await asyncio.to_thread(entered.wait,1)
                results=[]
                for route in ("health","readiness"):
                    try:results.append((await asyncio.wait_for(c.get("/api/v1/"+route),.15)).status_code==200)
                    except TimeoutError:results.append(False)
                assert results==[True,True]
            finally:
                release.set();await work;limiter.total_tokens=previous
    asyncio.run(run())

@pytest.mark.parametrize("route",["snapshot","refresh"])
def test_json_render_is_off_event_loop_and_probes_work_while_it_is_blocked(tmp_path,monkeypatch,route):
    instance=app(candidate,tmp_path);entered=threading.Event();release=threading.Event();render_threads=[]
    payload={"synthetic":True,"rows":[{"id":"synthetic","tokens":123,"cost":0.25,"missing":None,"label":"合成"}]*200}
    expected = {**payload, "usage_source": "session-jsonl", "data_sources": {
        "default": "session-jsonl", "available": ["session-jsonl"],
    }} if route == "snapshot" else payload
    service=instance.state.usage_service
    setattr(service,route,lambda **_:payload)
    original_render=candidate.JSONResponse.render
    def render(self,content):
        if isinstance(content, dict) and content.get("rows") is payload["rows"]:
            render_threads.append(threading.get_ident());entered.set()
            deadline=time.monotonic()+4
            while not release.is_set() and time.monotonic()<deadline:
                sum(i*i for i in range(2000))
        return original_render(self,content)
    monkeypatch.setattr(candidate.JSONResponse,"render",render)
    async def run():
        loop_thread=threading.get_ident()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=instance),base_url="http://127.0.0.1") as c:
            work=asyncio.create_task(c.get("/api/v1/snapshot") if route=="snapshot" else c.post("/api/v1/refresh"))
            try:
                assert await asyncio.to_thread(entered.wait,1)
                for name in ("health","readiness"):assert (await asyncio.wait_for(c.get("/api/v1/"+name),1.0)).status_code==200
                assert render_threads and all(t!=loop_thread for t in render_threads)
                assert not work.done() # probes completed while synthetic CPU render work was still active
            finally:release.set()
            response=await work;assert response.json()==expected
    asyncio.run(run())

def test_readiness_no_initialization_no_chmod_and_existing_failure_contract(tmp_path,monkeypatch):
    instance=app(candidate,tmp_path)
    store=instance.state.usage_service.store
    monkeypatch.setattr(store,"connect",lambda:pytest.fail("mutable store connection"))
    monkeypatch.setattr(store,"_private_files",lambda:pytest.fail("chmod"))
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=instance),base_url="http://127.0.0.1") as c:
            assert (await c.get("/api/v1/readiness")).json()=={"status":"ready"}
            (tmp_path/"assets/index.html").unlink()
            assert (await c.get("/api/v1/readiness")).status_code==503
            assert (await c.get("/api/v1/health")).status_code==200
    asyncio.run(run())


def test_slow_database_check_keeps_existing_client_budget_and_health_independent(tmp_path,monkeypatch):
    instance=app(candidate,tmp_path)
    entered=threading.Event();finished=threading.Event()
    real_connect=candidate.sqlite3.connect
    def delayed(*args,**kwargs):
        assert "timeout" not in kwargs  # preserve sqlite3's existing default
        entered.set();time.sleep(1.2)
        try:return real_connect(*args,**kwargs)
        finally:finished.set()
    monkeypatch.setattr(candidate.sqlite3,"connect",delayed)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=instance),base_url="http://127.0.0.1") as c:
            work=asyncio.create_task(c.get("/api/v1/readiness"))
            assert await asyncio.to_thread(entered.wait,1)
            assert (await asyncio.wait_for(c.get("/api/v1/health"),.5)).status_code==200
            assert not finished.is_set() and not work.done()
            result=await asyncio.wait_for(work,3)
            assert result.status_code==200 and result.json()=={"status":"ready"}
            assert finished.is_set()
    asyncio.run(run())
