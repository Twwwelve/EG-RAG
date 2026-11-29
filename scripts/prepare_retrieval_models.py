"""Resume bounded range downloads and verify published model SHA-256 hashes."""
import concurrent.futures
import hashlib
from pathlib import Path
import urllib.request

ROOT = Path(__file__).resolve().parents[1] / 'runtime/models'
SPECS = [
    ('Qdrant/paraphrase-multilingual-MiniLM-L12-v2-onnx-Q', 'model_optimized.onnx', 'embedding-local', 235052644,
     '634d0f66c29dc934c8fa72b8a4fe91dd4d420a22f1d82a241058d4316e659a99'),
    ('onnx-community/bge-reranker-v2-m3-ONNX', 'onnx/model_int8.onnx', 'reranker-local', 570727094,
     '912fc1215c2dbff6499700534bd8d31253af01573861abbfc43afd1fab6cce5d'),
]

def prepare(spec):
    repo, name, folder, size, digest = spec
    target = ROOT / folder / name
    directory = ROOT / folder
    directory.mkdir(parents=True, exist_ok=True)
    for asset in ('config.json', 'tokenizer_config.json', 'special_tokens_map.json', 'tokenizer.json'):
        destination = directory / asset
        if not destination.exists() or not destination.stat().st_size:
            with urllib.request.urlopen(f'https://huggingface.co/{repo}/resolve/main/{asset}?download=true', timeout=60) as response:
                destination.write_bytes(response.read())
    if target.exists():
        with target.open('rb') as source:
            valid = hashlib.file_digest(source, 'sha256').hexdigest() == digest
        if valid:
            print(folder, 'already verified', flush=True)
            return
    parts = target.parent / (target.name + '.parts')
    parts.mkdir(parents=True, exist_ok=True)
    step = 2 * 1048576
    def get(start):
        end = min(start + step, size) - 1
        out = parts / str(start)
        if out.exists() and out.stat().st_size == end-start+1:
            return
        for attempt in range(3):
            try:
                url = f'https://huggingface.co/{repo}/resolve/main/{name}?download=true&segment={start}'
                request = urllib.request.Request(url, headers={'Range':f'bytes={start}-{end}'})
                with urllib.request.urlopen(request, timeout=30) as response:
                    if response.status != 206 or response.headers.get('Content-Range') != f'bytes {start}-{end}/{size}':
                        raise ValueError('Unexpected response range')
                    data = response.read()
                if len(data) != end-start+1:
                    raise ValueError('Incomplete segment')
                out.write_bytes(data)
                return
            except Exception:
                if attempt == 2:
                    raise
    starts = list(range(0, size, step))
    with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
        jobs = [pool.submit(get, start) for start in starts]
        for count, future in enumerate(concurrent.futures.as_completed(jobs), 1):
            future.result()
            if count % 30 == 0:
                print(folder, count, '/', len(starts), flush=True)
    digest_actual = hashlib.sha256()
    with target.with_suffix('.assembled').open('wb') as output:
        for start in starts:
            data = (parts / str(start)).read_bytes()
            output.write(data)
            digest_actual.update(data)
    if digest_actual.hexdigest() != digest:
        raise ValueError('Model SHA-256 mismatch')
    target.with_suffix('.assembled').replace(target)
    print(folder, 'verified', flush=True)

if __name__ == '__main__':
    for spec in SPECS:
        prepare(spec)
