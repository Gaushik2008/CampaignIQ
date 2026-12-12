"""Package the reviewed source and the validated scored run only."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from evaluation.main import evaluate

code = Path(__file__).resolve().parent
root = code.parent
if __name__ == "__main__":
    archive = root / "code.zip"
    if archive.exists():
        raise FileExistsError("Move previous code.zip aside")
    traces = list((code / "traces").glob("case_*.json"))
    if len(traces) != 500:
        raise ValueError("Expected 500 case traces")
    evaluate(root / "output.csv", code / "traces")
    files = [
        *code.glob("*.py"),
        *traces,
        code / "README.md",
        code / ".env.example",
        code / "requirements.txt",
        code / "evaluation/main.py",
        code / "evaluation/evaluation.md",
        code / "evaluation/usage_report.md",
    ]
    with ZipFile(archive, "x", ZIP_DEFLATED) as out:
        for f in files:
            out.write(f, f.relative_to(code))
    with ZipFile(archive) as check:
        if check.testzip() or set(check.namelist()) != {str(f.relative_to(code)) for f in files}:
            raise ValueError("Archive verification failed")
