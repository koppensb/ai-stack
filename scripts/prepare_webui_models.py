"""Populate the persistent WebUI cache during installation and test it offline."""
import os
import sys


def main():
    if sys.argv[1:] not in (["prepare"], ["verify"]):
        raise SystemExit("Expected prepare or verify")
    offline = sys.argv[1] == "verify"
    from faster_whisper import WhisperModel
    from sentence_transformers import SentenceTransformer
    import tiktoken

    embedding = os.environ.get("EMBEDDING_MODEL") or os.environ.get("RAG_EMBEDDING_MODEL")
    if not embedding:
        raise SystemExit("The selected WebUI image must declare its default embedding model")
    for model in dict.fromkeys((embedding, os.environ.get("AUXILIARY_EMBEDDING_MODEL"))):
        if model:
            SentenceTransformer(model, device="cpu", local_files_only=offline, trust_remote_code=False)
    reranker = os.environ.get("RERANKING_MODEL") or os.environ.get("RAG_RERANKING_MODEL")
    if reranker:
        from sentence_transformers import CrossEncoder
        CrossEncoder(reranker, device="cpu", local_files_only=offline, trust_remote_code=False)
    WhisperModel(os.environ["WHISPER_MODEL"], device="cpu", compute_type="int8",
                 download_root=os.environ["WHISPER_MODEL_DIR"], local_files_only=offline)
    tiktoken.get_encoding(os.environ.get("TIKTOKEN_ENCODING_NAME", "cl100k_base"))
    print(f"WebUI model cache: {sys.argv[1]} succeeded")


if __name__ == "__main__":
    main()
