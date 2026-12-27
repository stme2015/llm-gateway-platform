import httpx

from gateway.providers import ready_providers

if __name__ == "__main__":
    providers = ready_providers()
    if not providers:
        print("No provider has both a key and a model name in .env")
    for p in providers:
        try:
            r = httpx.post(
                f"{p.base_url}/chat/completions",
                headers=p.headers(),
                json=p.body({"messages": [{"role": "user", "content": "Say hello."}]}),
                timeout=30,
            )
        except httpx.HTTPError as e:
            print(f"{p.name}: FAILED, could not connect ({type(e).__name__})")
            continue
        if r.status_code == 200:
            print(f"{p.name}: OK, model: {p.model}, tokens used: {r.json().get('usage')}")
        else:
            print(f"{p.name}: FAILED {r.status_code}: {r.text[:300]}")
