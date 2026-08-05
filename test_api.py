import requests
import json
import os

def test_api():
    key = os.getenv("AEGIS_PROJECT_KEY", "ag_Qittxm5PoAOVZNSzNFMdQu_nzsm_2rR8LDdU1fML")
    base_url = os.getenv("AEGIS_BACKEND_URL", "https://aegis-sdk-backend.vercel.app").rstrip("/")
    print(f"Testing against base URL: {base_url}")
    print(f"Testing key: {key}")
    try:
        res = requests.post(
            f"{base_url}/api/sdk/auth",
            headers={"Authorization": f"Bearer {key}"},
            timeout=10
        )
        print("Status:", res.status_code)
        print("Response:", res.text)
    except Exception as e:
        print("Error:", e)

if __name__ == "__main__":
    test_api()
