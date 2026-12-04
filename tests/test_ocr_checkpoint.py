import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest

from lexo.batch import BatchOcrConfig, run_batch_ocr
from lexo.domain.events import Event, PageCompleted
from lexo.domain.models import OcrResult, PageImage
from lexo.domain.ranges import PageRanges
from lexo.infra.settings import Settings
from lexo.pdf.pymupdf_toolkit import PyMuPdfToolkit
from lexo.pipeline.engine import CancellationToken, Cancelled
from lexo.services import LexoService

MakePdf = Callable[[Path, int], Path]


class RecordingProvider:
    name = "test"
    supports_offline = True

    def __init__(self) -> None:
        self.calls: list[int] = []
        self.fail_at: int | None = None

    async def ocr_page(self, image: PageImage, *, lang: str | None = None) -> OcrResult:
        self.calls.append(image.index)
        if image.index == self.fail_at:
            raise ValueError("OCR unavailable")
        return OcrResult(f"OCR page {image.index + 1}")


def test_cancel_and_reopen_ocr(
    make_pdf: MakePdf, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_pdf(tmp_path / "book.pdf", 3)
    database = tmp_path / "checkpoints.db"
    provider = RecordingProvider()
    monkeypatch.setattr("lexo.providers.get_provider", lambda *_: provider)
    service = LexoService(Settings(concurrency=1), PyMuPdfToolkit())
    checkpoint = service.ocr_checkpoint(source, database, provider="test", force_ocr=True)
    token = CancellationToken()

    def stop_after_first_page(event: Event) -> None:
        if isinstance(event, PageCompleted):
            token.cancel()

    with pytest.raises(Cancelled):
        asyncio.run(
            service.ocr(
                source,
                provider="test",
                force_ocr=True,
                checkpoint=checkpoint,
                token=token,
                on_event=stop_after_first_page,
            )
        )
    assert provider.calls == [0]
    checkpoint.save_edit(0, "Proofread")

    reopened = LexoService(Settings(concurrency=1), PyMuPdfToolkit())
    checkpoint = reopened.ocr_checkpoint(source, database, provider="test", force_ocr=True)
    assert checkpoint.edits() == {0: "Proofread"}
    assert [page.text for page in checkpoint.pages()] == ["OCR page 1"]
    doc = asyncio.run(
        reopened.ocr(
            source,
            provider="test",
            force_ocr=True,
            checkpoint=checkpoint,
            ranges=PageRanges.parse("1,3"),
        )
    )
    assert provider.calls == [0, 2]
    assert [page.index for page in doc.pages] == [0, 2]
    assert [page.text for page in doc.pages] == ["OCR page 1", "OCR page 3"]
    assert checkpoint.edits() == {0: "Proofread"}
    asyncio.run(
        reopened.ocr(
            source,
            provider="test",
            force_ocr=True,
            checkpoint=checkpoint,
            ranges=PageRanges.parse("1"),
            reprocess=True,
        )
    )
    assert provider.calls == [0, 2, 0]
    assert checkpoint.edits() == {0: "Proofread"}

    changed = make_pdf(tmp_path / "different.pdf", 4)
    assert not reopened.ocr_checkpoint(changed, database, provider="test", force_ocr=True).pages()
    assert not reopened.ocr_checkpoint(
        source, database, provider="test", force_ocr=True, lang="en"
    ).pages()


def test_batch_retries_only_a_failed_page(
    make_pdf: MakePdf, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_pdf(tmp_path / "book.pdf", 3)
    output = tmp_path / "export"
    config = BatchOcrConfig((source,), output)
    provider = RecordingProvider()
    provider.fail_at = 1
    monkeypatch.setattr("lexo.providers.get_provider", lambda *_: provider)
    monkeypatch.setattr("lexo.infra.auth_google.get_credentials", lambda: None)
    service = LexoService(Settings(concurrency=1), PyMuPdfToolkit())

    summary = asyncio.run(run_batch_ocr(service, config))
    assert summary.failed == 1
    assert set(provider.calls) == {0, 1, 2}
    assert not config.output_for(source).exists()

    provider.fail_at = None
    provider.calls.clear()
    summary = asyncio.run(run_batch_ocr(service, config))
    assert provider.calls == [1]
    assert summary.written == 1
    assert config.output_for(source).read_text(encoding="utf-8").split() == (
        "OCR page 1 OCR page 2 OCR page 3".split()
    )
