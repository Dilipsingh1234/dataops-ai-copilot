"""Prepare source-grounded Markdown chunks for local document embeddings."""

import hashlib
import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DOCUMENTS = (
    "docs/schema_dictionary.md",
    "docs/business_metrics.md",
    "docs/ingestion_pipeline.md",
    "docs/data_validation.md",
    "docs/troubleshooting.md",
)
MODEL = "sentence-transformers/all-MiniLM-L6-v2"
REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
CHUNKER_VERSION = "1"
MAX_TOKENS = 200


def load_model():
    """Load the approved immutable model revision on the CPU."""
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(MODEL, revision=REVISION, device="cpu")


def chunk_documents(tokenizer, root=ROOT):
    """Return deterministic chunks with exact source spans and embedding context."""
    chunks = []
    for source_path in DOCUMENTS:
        path = root / source_path
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Missing or unsafe documentation file: {source_path}")
        raw = path.read_bytes()
        text = raw.decode("utf-8")
        lines = text.splitlines(keepends=True)
        document_hash = hashlib.sha256(raw).hexdigest()
        headings = []
        section_lines = []
        skip = False

        def emit_section():
            if not section_lines or not headings:
                return
            heading_path = " > ".join(heading for _, heading in headings)
            table_header = None
            current = []
            current_header = None

            def build_input(parts, header):
                body = "".join(line for _, line in parts)
                context = header if header and not body.lstrip().startswith(header.splitlines()[0]) else ""
                return heading_path + "\n\n" + context + body

            def emit():
                if not current:
                    return
                body = "".join(line for _, line in current)
                embedding_input = build_input(current, current_header)
                token_count = len(tokenizer.encode(embedding_input, add_special_tokens=True, truncation=False))
                identity = json.dumps([source_path, heading_path, current[0][0], current[-1][0],
                                       hashlib.sha256(body.encode("utf-8")).hexdigest(), CHUNKER_VERSION],
                                      ensure_ascii=False, separators=(",", ":"))
                chunks.append({"chunk_id": hashlib.sha256(identity.encode("utf-8")).hexdigest(),
                               "source_path": source_path, "heading_path": heading_path,
                               "start_line": current[0][0], "end_line": current[-1][0],
                               "document_sha256": document_hash,
                               "content_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
                               "content": body, "embedding_input": embedding_input,
                               "token_count": token_count, "chunker_version": CHUNKER_VERSION,
                               "embedding_model": MODEL, "embedding_revision": REVISION})

            units = []
            paragraph = []
            for number, line in section_lines:
                separate = (not line.strip() or line.lstrip().startswith("|")
                            or re.match(r"^\s*(?:[-*+]\s|\d+[.)]\s)", line))
                if separate and paragraph:
                    units.append(paragraph)
                    paragraph = []
                if separate:
                    units.append([(number, line)])
                else:
                    paragraph.append((number, line))
            if paragraph:
                units.append(paragraph)

            for unit in units:
                number, line = unit[0]
                if not line.strip() and not current:
                    continue
                if line.lstrip().startswith("|"):
                    if table_header is None:
                        table_header = line
                    elif re.match(r"^\s*\|[\s:|\-]+\|\s*$", line):
                        table_header += line
                elif line.strip():
                    table_header = None
                header = table_header if line.lstrip().startswith("|") else None
                candidate = current + unit
                candidate_header = current_header if current else header
                if len(tokenizer.encode(build_input(candidate, candidate_header), add_special_tokens=True,
                                        truncation=False)) > MAX_TOKENS:
                    emit()
                    current = unit
                    current_header = header
                    if len(tokenizer.encode(build_input(current, current_header), add_special_tokens=True,
                                            truncation=False)) > MAX_TOKENS:
                        raise ValueError(f"Source line exceeds token limit: {source_path}:{number}")
                else:
                    current = candidate
                    current_header = candidate_header
            emit()

        for number, line in enumerate(lines, 1):
            match = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
            if match:
                emit_section()
                section_lines = []
                level, heading = len(match.group(1)), match.group(2)
                while headings and headings[-1][0] >= level:
                    headings.pop()
                headings.append((level, heading))
                skip = heading == "Verified against source files"
            elif not skip:
                section_lines.append((number, line))
        emit_section()
    return chunks


def embed_chunks(model, chunks):
    """Encode chunks and reject unexpected shape or non-finite values."""
    import numpy as np

    vectors = model.encode([chunk["embedding_input"] for chunk in chunks],
                           convert_to_numpy=True, show_progress_bar=False)
    if vectors.shape != (len(chunks), 384) or not np.isfinite(vectors).all():
        raise ValueError("Invalid embedding dimensions or non-finite values")
    return vectors
