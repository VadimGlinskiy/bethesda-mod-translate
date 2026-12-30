"""Pure token estimation and batch/dialogue-scene packing helpers."""
from __future__ import annotations

import math

from translator.text_utils import _meaningful_sctx


def _token_bounds(text: str) -> tuple[int, int]:
    if not text:
        return 0, 0
    return max(1, math.ceil(len(text) / 4.5)), max(1, math.ceil(len(text) / 3.0))


def _output_token_estimate(text: str, *, upper: bool) -> int:
    if not text:
        return 0
    words = len(text.split())
    lower_in, high_in = _token_bounds(text)
    if upper:
        return max(8, math.ceil(words * 1.8 + 8), math.ceil(high_in * 1.15 + 6))
    return max(4, math.ceil(words * 1.1 + 4), math.ceil(lower_in * 0.85 + 4))


def _pack_flat_batches(
    rows: list[tuple[str, int]],
    *,
    capacity: int,
    output_reserve: int,
    max_rows: int,
    prompt_tokens: int,
    upper: bool,
) -> list[dict]:
    batches = []
    cur_targets = []
    used_in = 0
    used_out = 0
    used_rows = 0

    def flush():
        nonlocal cur_targets, used_in, used_out, used_rows
        if not used_rows:
            return
        batches.append({
            'target_indices': cur_targets,
            'context_indices': [],
            'payload_tokens': used_in,
            'context_tokens': 0,
            'repeated_context_tokens': 0,
            'input_tokens': prompt_tokens + used_in,
            'output_tokens': used_out,
            'output_reserve': output_reserve,
        })
        cur_targets = []
        used_in = used_out = used_rows = 0

    for text, idx in rows:
        lower, high = _token_bounds(text)
        row_in = (high if upper else lower) + (12 if upper else 6)
        row_out = _output_token_estimate(text, upper=upper)
        pieces = max(1, math.ceil(row_in / capacity), math.ceil(row_out / output_reserve))
        for _ in range(pieces):
            piece_in = min(capacity, max(1, math.ceil(row_in / pieces)))
            piece_out = min(output_reserve, max(1, math.ceil(row_out / pieces)))
            if used_rows and (
                used_rows >= max_rows
                or used_in + piece_in > capacity
                or used_out + piece_out > output_reserve
            ):
                flush()
            cur_targets.append(idx)
            used_in += piece_in
            used_out += piece_out
            used_rows += 1
    flush()
    return batches


def extract_dialogue_scenes(
    esps: list,
    plan: dict,
    *,
    dial_text_fields: set,
    info_text_fields: set,
) -> list[dict]:
    """Group dialogue rows into isolated scenes (one DIAL.FULL + its INFO lines/SCTX)."""
    scenes = []
    current = None

    def close_scene():
        nonlocal current
        if current and any(row['is_target'] for row in current['rows']):
            scenes.append(current)
        current = None

    for idx, esp in enumerate(esps):
        grup = esp.findtext('GRUP') or ''
        champ = esp.findtext('CHAMP') or ''
        if (grup, champ) in dial_text_fields:
            close_scene()
            current = {
                'scene_idx': idx,
                'rows': [{
                    'idx': idx,
                    'grup': 'DIAL',
                    'is_target': plan['category_by_idx'][idx] == 'model',
                    'text': esp.findtext('ORIGINAL') or '',
                    'sctx': '',
                }],
            }
        elif (grup, champ) in info_text_fields and current is not None:
            current['rows'].append({
                'idx': idx,
                'grup': 'INFO',
                'is_target': plan['category_by_idx'][idx] == 'model',
                'text': esp.findtext('ORIGINAL') or '',
                'sctx': '',
            })
        elif grup == 'INFO' and champ == 'SCTX' and current is not None and current['rows']:
            sctx = _meaningful_sctx(esp.findtext('ORIGINAL') or '')
            if sctx:
                current['rows'][-1]['sctx'] = sctx
    close_scene()
    return scenes


def _pack_dialogue_scenes(
    scenes: list[dict],
    *,
    capacity: int,
    output_reserve: int,
    max_rows: int,
    prompt_tokens: int,
    upper: bool,
) -> list[dict]:
    """Pack dialogue scenes without leaking context across scenes."""
    batches = []

    def row_ctx_tokens(row: dict) -> int:
        text = row['text'] + (f" | SCTX: {row['sctx']}" if row['sctx'] else '')
        low, high = _token_bounds(text)
        return (high if upper else low) + (8 if upper else 4)

    for scene in scenes:
        rows = scene['rows']
        header = rows[0]
        header_is_ctx = not header['is_target'] and bool(header['text'].strip())

        scene_batches = []
        seen_ctx_ids = set()
        recent_rows = []
        pending_ctx = []

        cur_targets = []
        cur_ctx_ids = []
        cur_ctx_tok = 0
        cur_rep_tok = 0
        cur_payload_tok = 0
        cur_out_tok = 0
        cur_target_count = 0

        def init_continuation():
            nonlocal cur_ctx_ids, cur_ctx_tok, cur_rep_tok
            carry = []
            if header_is_ctx and header['idx'] not in [r['idx'] for r in recent_rows[-2:]]:
                carry.append(header)
            carry.extend(recent_rows[-2:])
            max_carry = max(0, capacity // 2)
            for crow in carry:
                ctok = row_ctx_tokens(crow)
                if cur_ctx_tok + ctok > max_carry:
                    continue
                cur_ctx_ids.append(crow['idx'])
                cur_ctx_tok += ctok
                if crow['idx'] in seen_ctx_ids:
                    cur_rep_tok += ctok
                else:
                    seen_ctx_ids.add(crow['idx'])

        def flush_scene_batch():
            nonlocal cur_targets, cur_ctx_ids, cur_ctx_tok, cur_rep_tok
            nonlocal cur_payload_tok, cur_out_tok, cur_target_count
            if not cur_target_count:
                return
            scene_batches.append({
                'scene_idx': scene['scene_idx'],
                'target_indices': cur_targets,
                'context_indices': cur_ctx_ids,
                'payload_tokens': cur_payload_tok,
                'context_tokens': cur_ctx_tok,
                'repeated_context_tokens': cur_rep_tok,
                'input_tokens': prompt_tokens + cur_payload_tok + cur_ctx_tok,
                'output_tokens': cur_out_tok,
                'output_reserve': output_reserve,
            })
            cur_targets = []
            cur_ctx_ids = []
            cur_ctx_tok = cur_rep_tok = cur_payload_tok = cur_out_tok = cur_target_count = 0

        for row in rows:
            if not row['is_target']:
                if row['text'].strip() or row['sctx']:
                    pending_ctx.append(row)
                recent_rows.append(row)
                continue

            text_for_in = row['text'] + (f" | SCTX: {row['sctx']}" if row['sctx'] else '')
            low, high = _token_bounds(text_for_in)
            row_in = (high if upper else low) + (12 if upper else 6)
            row_out = _output_token_estimate(row['text'], upper=upper)

            if cur_target_count == 0 and scene_batches:
                init_continuation()

            if pending_ctx:
                max_ctx_budget = max(0, capacity - cur_payload_tok - min(row_in, capacity))
                for crow in pending_ctx:
                    if crow['idx'] in cur_ctx_ids:
                        continue
                    ctok = row_ctx_tokens(crow)
                    if cur_ctx_tok + ctok <= max_ctx_budget:
                        cur_ctx_ids.append(crow['idx'])
                        cur_ctx_tok += ctok
                        if crow['idx'] in seen_ctx_ids:
                            cur_rep_tok += ctok
                        else:
                            seen_ctx_ids.add(crow['idx'])
                pending_ctx = []

            pieces = max(1, math.ceil(row_in / capacity), math.ceil(row_out / output_reserve))
            for _ in range(pieces):
                piece_in = min(capacity, max(1, math.ceil(row_in / pieces)))
                piece_out = min(output_reserve, max(1, math.ceil(row_out / pieces)))
                if cur_target_count and (
                    cur_target_count >= max_rows
                    or cur_payload_tok + cur_ctx_tok + piece_in > capacity
                    or cur_out_tok + piece_out > output_reserve
                ):
                    flush_scene_batch()
                    init_continuation()
                    if cur_ctx_tok + piece_in > capacity:
                        cur_ctx_ids = []
                        cur_ctx_tok = cur_rep_tok = 0
                cur_targets.append(row['idx'])
                cur_payload_tok += piece_in
                cur_out_tok += piece_out
                cur_target_count += 1
            seen_ctx_ids.add(row['idx'])
            recent_rows.append(row)

        flush_scene_batch()
        batches.extend(scene_batches)
    return batches


def _pack_estimate_requests(
    rows: list[tuple[str, int]],
    capacity: int,
    max_rows: int,
    *,
    upper: bool,
    output_reserve: int = 3072,
    prompt_tokens: int = 1200,
) -> int:
    return len(_pack_flat_batches(
        rows,
        capacity=capacity,
        output_reserve=output_reserve,
        max_rows=max_rows,
        prompt_tokens=prompt_tokens,
        upper=upper,
    ))
