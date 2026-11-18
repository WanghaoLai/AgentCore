import asyncio

import httpx
from app import main


def test_frontend_production_assets_and_spa_routes(monkeypatch, tmp_path):
    async def scenario():
        monkeypatch.setattr(main, "FRONTEND", tmp_path)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(main.app), base_url="http://test"
        ) as client:
            assert (await client.get("/app/workbench")).status_code == 503
            dist = tmp_path / "dist"
            (dist / "assets").mkdir(parents=True)
            (dist / "index.html").write_text("<html>AgentCore compiled app</html>")
            (dist / "assets" / "app.js").write_text('console.log("app")')
            (tmp_path / ".env").write_text("PRIVATE=value")
            for path in ("/app/", "/app/workbench", "/app/agents", "/app/profile"):
                response = await client.get(path)
                assert response.status_code == 200 and "compiled app" in response.text
                assert response.headers["cache-control"] == "no-cache"
            response = await client.get("/app/assets/app.js")
            assert response.status_code == 200
            assert "javascript" in response.headers["content-type"]
            assert "immutable" in response.headers["cache-control"]
            for path in ("/app/assets/missing.js", "/app/.env", "/app/%2e%2e/.env"):
                assert (await client.get(path)).status_code == 404
            assert (await client.get("/app")).status_code == 307

    asyncio.run(scenario())
