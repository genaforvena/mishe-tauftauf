from types import SimpleNamespace



def test_budget_excess_never_calls_predict():
    from mishe_tauftauf.laya_analysis import choose
    class Tokenizer:
        mask_token = '[MASK]'
        def __call__(self, text, **kwargs):
            return {'input_ids': text.split()}
    class Agent:
        tok = Tokenizer()
        def predict(self, *args, **kwargs):
            raise AssertionError('must not truncate or predict')
    common = SimpleNamespace(serialize_state=lambda s: 'word '*1100,
                             render_options=lambda q: ['short'], build_sequence=lambda *a: (list(range(100)), []))
    result = choose({'question': 'Which analysis?', 'analyses': {'unknown': 'Read evidence'}, 'state': {}}, Agent(), common)
    assert result['selection'] == 'unknown'
    assert result['available'] is False


def test_file_sha256_streams_across_chunk_boundaries(tmp_path):
    import hashlib
    from mishe_tauftauf.laya_analysis import file_sha256
    data = bytes(range(256)) * (3 * 1024 + 7)  # spans several 1 MiB chunks, uneven tail
    path = tmp_path / 'weights.bin'
    path.write_bytes(data)
    assert file_sha256(path) == hashlib.sha256(data).hexdigest()


def test_checkpoint_hashes_reuses_weights_digest(tmp_path, monkeypatch):
    from mishe_tauftauf import laya_analysis
    checkpoint = tmp_path / 'checkpoint'
    (checkpoint / 'encoder').mkdir(parents=True)
    (checkpoint / 'model.safetensors').write_bytes(b'weights')
    (checkpoint / 'encoder' / 'config.json').write_text('{}')
    calls = []

    def fake_sha256(path):
        calls.append(path.name)
        return 'digest-' + path.name

    monkeypatch.setattr(laya_analysis, 'file_sha256', fake_sha256)
    hashes = laya_analysis.checkpoint_hashes(checkpoint, 'pinned-weights')
    assert hashes['model.safetensors'] == 'pinned-weights'
    assert hashes['encoder/config.json'] == 'digest-config.json'
    assert calls == ['config.json']
