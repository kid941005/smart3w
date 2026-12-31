#!/usr/bin/env python3
"""在真实网络运行固定智能体搜索用例；失败（含上游不可用）时退出码 2。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from smart3w_eval import evaluate_agent_outputs, load_agent_cases  # noqa: E402
from smart3w_mcp_tools.search import smart3w_search  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', default='', help='固定用例 JSON，默认 eval/agent_search_cases.json')
    parser.add_argument('--out', default='', help='可选：将完整报告原子写入指定路径')
    args = parser.parse_args()
    cases = load_agent_cases(args.dataset or None)
    outputs: dict[str, dict] = {}
    for case in cases:
        for provider, label in (('deepseek', 'deepseek'), ('', 'default')):
            kwargs = {'provider': provider} if provider else {}
            # 先 compact 建立或命中完整核心缓存；再 full 只切换出口投影。
            for mode in ('compact', 'full'):
                key = f'{label}_{mode}'
                try:
                    outputs[key] = smart3w_search(case['query'], count=int(case.get('min_results', 10)), response_mode=mode, **kwargs)
                except Exception as exc:  # 上游/传输异常逐项记录，不伪装成通过
                    outputs[key] = {'success': False, 'error': f'{type(exc).__name__}: {exc}', 'results': []}
                print(f'[{case["id"]}] {key}: success={bool(outputs[key].get("success"))} results={len(outputs[key].get("results") or [])}', file=sys.stderr)
    report = evaluate_agent_outputs(outputs, cases)
    metrics: dict[str, dict] = {}
    for key, payload in outputs.items():
        metrics[key] = {'success': bool(payload.get('success')), 'provider': payload.get('provider'), 'provider_requested': payload.get('provider_requested'), 'providers_succeeded': payload.get('providers_succeeded'), 'low_confidence': payload.get('low_confidence'), 'cached': payload.get('cached'), 'error': payload.get('error'), 'result_count': len(payload.get('results') or [])}
    full_report = {'passed': report['passed'], 'cases': report['cases'], 'metrics': metrics}
    text = json.dumps(full_report, ensure_ascii=False, indent=2)
    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + '.tmp')
        temp.write_text(text + '\n', encoding='utf-8')
        temp.replace(target)
    print(text)
    return 0 if report['passed'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
