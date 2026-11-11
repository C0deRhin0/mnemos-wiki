"""Offline CPU query encoding against the current compiled Wiki embeddings."""

from pathlib import Path

MODEL = "BAAI/bge-small-en-v1.5"


class SemanticIndex:
    def __init__(self, model_dir):
        import numpy as np
        from onnxruntime import InferenceSession, SessionOptions
        from tokenizers import Tokenizer

        self.np = np
        directory = Path(model_dir)
        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.no_padding()
        options = SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        self.encoder = InferenceSession(
            str(directory / "model_optimized.onnx"),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        self.generation = None

    def encode(self, query):
        np = self.np
        tokens = self.tokenizer.encode(query)
        inputs = {
            key: np.asarray([value], dtype=np.int64)
            for key, value in (
                ("input_ids", tokens.ids),
                ("attention_mask", tokens.attention_mask),
                ("token_type_ids", tokens.type_ids),
            )
        }
        vector = self.encoder.run(None, inputs)[0][0, 0]
        return vector / max(float(np.linalg.norm(vector)), 1e-12)

    def ranks(self, db, generation, query, in_scope):
        np = self.np
        if generation != self.generation:
            # Join the publisher's revision stamps; only compiled embeddings enter this cache.
            rows = db.execute(
                """
                SELECT n.id,NULL,e.vector FROM embeddings e JOIN notes n ON e.item_id=n.id
                WHERE e.item_kind='compiled_page' AND e.content_hash=n.content_hash AND n.privacy='safe-summary'
                AND e.model=? AND e.dim=384 AND length(e.vector)=1536
                UNION ALL
                SELECT c.note_id,c.id,e.vector FROM embeddings e JOIN compiled_chunks c ON e.item_id=c.id
                WHERE e.item_kind='compiled_chunk' AND e.content_hash=c.content_hash AND c.privacy='safe-summary'
                AND e.model=? AND e.dim=384 AND length(e.vector)=1536""",
                (MODEL, MODEL),
            )
            ids, chunks, vectors = [], [], []
            for ident, chunk, blob in rows:
                chunks.append(chunk)
                ids.append(ident)
                vectors.append(np.frombuffer(blob, dtype="<f4"))
            matrix = np.asarray(vectors, dtype=np.float32).reshape(-1, 384)
            norm = np.linalg.norm(matrix, axis=1, keepdims=True)
            self.matrix = matrix / np.maximum(norm, 1e-12)
            self.ids = ids
            self.chunks = chunks
            self.generation = generation
        if not self.ids:
            return []
        scores = self.matrix @ self.encode(query)
        seen = set()
        ranked = []
        for i in np.argsort(-scores, kind="stable"):
            ident = self.ids[i]
            if ident in seen:
                continue
            seen.add(ident)
            if in_scope(ident):
                ranked.append((ident, float(scores[i]), self.chunks[i]))
                if len(ranked) == 48:
                    break
        return ranked
