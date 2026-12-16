"""Application service layer: use cases shared by the CLI and the GUI.

This is GUI-free and engine-aware. It turns a file into an `ExtractedDoc`
(via embedded text or OCR) and renders it to an export format. Keeping it here
means the UI adapters stay thin and behaviour is identical across faces.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from lexo.domain.events import Event
from lexo.domain.models import ExtractedDoc, TextKind
from lexo.domain.ranges import PageRanges
from lexo.export import render
from lexo.infra.hashing import ocr_document_id
from lexo.infra.ocr_checkpoint import OcrCheckpoint, checkpoint_key
from lexo.infra.settings import Settings, load_settings
from lexo.pdf.pymupdf_toolkit import PyMuPdfToolkit
from lexo.pipeline.engine import CancellationToken, OcrEngine
from lexo.pipeline.postprocess import postprocess
from lexo.pipeline.router import OcrRouter
from lexo.ports.pdf_toolkit import PdfToolkit
from lexo.text.extractor import TextExtractor

EventSink = Callable[[Event], None]


@dataclass
class LexoService:
    settings: Settings
    toolkit: PdfToolkit

    @classmethod
    def create(cls) -> LexoService:
        return cls(load_settings(), PyMuPdfToolkit())

    def extract(self, path: Path, ranges: PageRanges | None = None) -> ExtractedDoc:
        return TextExtractor(self.toolkit).extract(path, ranges)

    def ocr_checkpoint_key(
        self,
        path: Path | list[Path],
        *,
        provider: str,
        lang: str | None = None,
        force_ocr: bool = False,
        doc_id: str | None = None,
    ) -> str:
        if isinstance(path, list):
            kind = "image set"
        else:
            kind = "pdf" if path.suffix.lower() == ".pdf" else "image"
        return checkpoint_key(
            kind,
            doc_id or ocr_document_id(path),
            provider,
            lang or self.settings.ocr_language,
            self.settings.render_dpi,
            force_ocr,
        )

    def ocr_checkpoint(
        self,
        path: Path | list[Path],
        database: Path,
        *,
        provider: str,
        lang: str | None = None,
        force_ocr: bool = False,
    ) -> OcrCheckpoint:
        doc_id = ocr_document_id(path)
        if isinstance(path, list):
            count = len(path)
        else:
            count = self.toolkit.page_count(path) if path.suffix.lower() == ".pdf" else 1
        key = self.ocr_checkpoint_key(
            path, provider=provider, lang=lang, force_ocr=force_ocr, doc_id=doc_id
        )
        checkpoint = OcrCheckpoint(database, key, doc_id, count)
        checkpoint.initialize()
        return checkpoint

    async def ocr(
        self,
        path: Path | list[Path],
        *,
        provider: str,
        lang: str | None = None,
        force_ocr: bool = False,
        ranges: PageRanges | None = None,
        on_event: EventSink | None = None,
        token: CancellationToken | None = None,
        checkpoint: OcrCheckpoint | Path | None = None,
        reprocess: bool = False,
    ) -> ExtractedDoc:
        if checkpoint is None:
            return await self._ocr(path, provider, lang, force_ocr, ranges, on_event, token)
        if isinstance(checkpoint, Path):
            checkpoint = self.ocr_checkpoint(
                path, checkpoint, provider=provider, lang=lang, force_ocr=force_ocr
            )
        store = checkpoint

        if token is not None:
            token.check()
        indexes = (ranges or PageRanges.all_pages()).resolve(checkpoint.page_count)
        cached = {
            page.index: page
            for page in checkpoint.pages()
            if page.kind != TextKind.FAILED and not (force_ocr and page.kind == TextKind.DIGITAL)
        }
        remaining = [index for index in indexes if reprocess or index not in cached]
        if not remaining:
            first = path[0] if isinstance(path, list) and path else path
            name = first.name if isinstance(first, Path) else "image set"
            return ExtractedDoc(
                checkpoint.doc_id, name, checkpoint.page_count, [cached[i] for i in indexes]
            )

        def record(event: Event) -> None:
            store.record_event(event)
            if on_event is not None:
                on_event(event)

        doc = await self._ocr(
            path,
            provider,
            lang,
            force_ocr,
            PageRanges.from_indexes(remaining),
            record,
            token,
            doc_id=checkpoint.doc_id,
        )
        checkpoint.save_pages(doc.pages)
        cached.update((page.index, page) for page in doc.pages)
        return replace(doc, pages=[cached[i] for i in indexes])

    async def _ocr(
        self,
        path: Path | list[Path],
        provider: str,
        lang: str | None,
        force_ocr: bool,
        ranges: PageRanges | None,
        on_event: EventSink | None,
        token: CancellationToken | None,
        *,
        doc_id: str | None = None,
    ) -> ExtractedDoc:
        from lexo.providers import get_provider

        use_lang = lang or self.settings.ocr_language
        # Validate Google sign-in once, up front. Otherwise an expired or revoked
        # token surfaces as every page failing through the engine's retry loop
        # (slow, N cryptic errors) instead of one clear "sign in again" message.
        if provider == "google":
            import asyncio

            from lexo.infra.auth_google import get_credentials

            await asyncio.to_thread(get_credentials)
        engine = OcrEngine(get_provider(provider, use_lang), concurrency=self.settings.concurrency)
        router = OcrRouter(
            self.toolkit,
            engine,
            dpi=self.settings.render_dpi,
            batch_size=self.settings.ocr_batch_size,
        )
        if isinstance(path, list):
            return await router.process_images(
                path,
                ranges,
                lang=use_lang,
                postprocessor=postprocess,
                on_event=on_event,
                token=token,
                doc_id=doc_id,
            )
        if path.suffix.lower() == ".pdf":
            return await router.process_pdf(
                path,
                ranges,
                lang=use_lang,
                force_ocr=force_ocr,
                postprocessor=postprocess,
                on_event=on_event,
                token=token,
                doc_id=doc_id,
            )
        return await router.process_image(
            path,
            lang=use_lang,
            postprocessor=postprocess,
            on_event=on_event,
            token=token,
            doc_id=doc_id,
        )

    def export(self, doc: ExtractedDoc, fmt: str) -> str:
        return render(doc, fmt)
