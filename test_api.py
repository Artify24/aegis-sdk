import requests
import json
import os

def test_api():
    key = "ag_Qittxm5PoAOVZNSzNFMdQu_nzsm_2rR8LDdU1fML"
    print(f"Testing key: {key}")
    try:
        res = requests.post(
            "http://localhost:8000/api/sdk/auth",
            headers={"Authorization": f"Bearer {key}"},
            timeout=5
        )
        print("Status:", res.status_code)
        print("Response:", res.text)
    except Exception as e:
        print("Error:", e)

if __name__ == "__main__":
    test_api()
