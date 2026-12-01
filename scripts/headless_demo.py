"""Exercise the revised CLI workflow with the approved synthetic benchmark."""
import argparse
import io
import json
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

from app.config import MODE, ROOT
from app.store import get_store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / "AS400_CLMAPP_Synthetic_Source.zip")
    parser.add_argument("--out", type=Path, default=ROOT / "samples")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if MODE != "local":
        parser.error("The synthetic walkthrough uses local workflow storage.")
    args.out.mkdir(parents=True, exist_ok=True)

    def cli(*command):
        return json.loads(subprocess.check_output([sys.executable, "-m", "app.cli", *map(str, command)]))

    draft = cli("run", args.source, "--name", "CLMAPP · Headless documentation benchmark")
    project = draft["project"]
    assert draft["status"] == "awaiting_review"
    packet = args.out / "clmapp-review.json"
    packet.write_text(json.dumps({"draft_revision": draft["revision"], "items": [{
        "section": "inventory", "anchor": "#inventory", "lane": "agent",
        "comment": "Recheck the source inventory against the export manifest."
    }]}, indent=2) + "\n", encoding="utf-8")
    submitted = cli("feedback", project, packet)
    issue = submitted["review_feedback"][-1]["items"][0]["id"]
    revised = cli("rerun", project, "--automatic", "--item", issue)
    assert revised["status"] == "awaiting_review" and revised["revision"] == 2
    assert any(row.get("feedback_ids") == [issue] and row.get("phase") == "discovery" for row in revised["history"])
    approved = cli("approve", project, "--revision", revised["revision"])
    assert approved["status"] == "awaiting_publication"
    done = cli("publish", project)
    assert done["status"] == "published"
    release = done["releases"][-1]
    data = get_store().read(release["bundle"])
    with ZipFile(io.BytesIO(data)) as package:
        doc = json.loads(package.read("documentation.json"))
        assert len(doc["sections"]) == 15 and package.testzip() is None
    (args.out / "clmapp-documentation.zip").write_bytes(data)
    (args.out / "clmapp-documentation.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    result = {"project_id": project, "run_id": done["run_id"], "source": done["source"],
              "documentation_url": f"http://127.0.0.1:{args.port}/",
              "revision": done["revision"], "release": release["id"], "quality": doc["quality"],
              "history": done["history"], "review_feedback": done["review_feedback"]}
    (args.out / "execution-results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result | {"history": []}, ensure_ascii=True))


if __name__ == "__main__":
    main()

