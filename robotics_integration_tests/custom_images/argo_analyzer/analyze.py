import json
import os
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen


def blob_url(location):
    endpoint, sas = json.loads(os.environ["BLOB_ENDPOINTS"])[location["storageAccount"]]
    container = location["blobContainer"]
    blob = quote(location["blobName"])
    return f"{endpoint}/{container}/{blob}?{sas}"


step = os.environ["STEP"]
scenario = os.environ["SCENARIO"]
(source,) = json.loads(os.environ["INPUTS"])
destination = json.loads(os.environ["OUTPUT"])
source_account = os.environ["RAW_ACCOUNT"] if step == "anonymizer" else "armadaanon"
assert source["storageAccount"] == source_account, source
assert destination["storageAccount"] == (
    "armadaanon" if step == "anonymizer" else "armadavis"
), destination

# These are test storage locations, not real analyzer outputs. Read the actual
# upstream bytes so broken wiring cannot pass on output JSON alone.
with urlopen(blob_url(source), timeout=15) as response:
    data = response.read()
assert data, source
if step == "fencilla" and scenario == "failed":
    raise SystemExit("Synthetic Fencilla analyzer failure")

result = {"outputBlobStorageLocation": destination}
if step == "rain-drop":
    result["rain"] = scenario == "rain"
    data = json.dumps({"rain": result["rain"]}).encode()
elif step == "anonymizer":
    result["isPersonInImage"] = False
elif step == "fencilla":
    result.update(isBreak=False, confidence=0.9)
else:
    raise ValueError(f"Unknown test analyzer {step}")

with urlopen(
    Request(
        blob_url(destination),
        data=data,
        method="PUT",
        headers={"x-ms-blob-type": "BlockBlob", "x-ms-version": "2023-11-03"},
    ),
    timeout=15,
):
    pass
Path("/tmp/result.json").write_text(json.dumps(result), encoding="utf-8")
