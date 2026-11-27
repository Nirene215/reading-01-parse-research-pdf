#!/usr/bin/env python3
"""Parse supplied PDFs and save an honest, contract-aware PARTIAL case result.

The agent must complete the scientific task and inspect evidence before declaring success.
Only Python stdlib is imported until a PDF is actually parsed.
"""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time


def save_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def contract_skeleton(contract):
    """Common contract encodings only; null means unknown, never an invented answer."""
    if not isinstance(contract, dict):
        if isinstance(contract, list):
            return {str(x): None for x in contract if isinstance(x, str)}
        return {}
    required = [key for key in contract.get('required', []) if isinstance(key, str)]
    if isinstance(contract.get('properties'), dict):
        return {key: None for key in list(contract['properties']) + required}
    fields = contract.get('fields')
    if isinstance(fields, list):
        named = [(x if isinstance(x, str) else x['name'])
                 for x in fields if isinstance(x, str) or (isinstance(x, dict) and isinstance(x.get('name'), str))]
        return {key: None for key in named + required}
    if isinstance(fields, dict):
        return {key: None for key in list(fields) + required}
    if isinstance(contract.get('required'), list):
        return {key: None for key in contract['required'] if isinstance(key, str)}
    schema_words = {'type', '$schema', '$ref', '$defs', 'title', 'description', 'additionalProperties'}
    return {key: None for key in contract if key not in schema_words}


def pdf_strings(value):
    """Discover literal local PDF paths; never follow URLs or execute document strings."""
    if isinstance(value, str):
        if value.lower().endswith('.pdf') and '\n' not in value and not re.match(r'^[a-z]+://', value, re.I):
            yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if key not in {'output_contract', 'expected', 'expected_output', 'answer', 'reference_answer'}:
                yield from pdf_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from pdf_strings(item)


def resolve_pdfs(case, case_path, explicit):
    paths, missing = [], []
    for item in explicit or list(pdf_strings(case)):
        path = Path(item)
        if not path.is_absolute():
            path = case_path.parent / path
        path = path.resolve()
        if path.is_file():
            if path not in paths:
                paths.append(path)
        else:
            missing.append(str(path))
    return paths, missing


def run(args):
    start = time.monotonic()
    case_path = Path(args.case).resolve()
    out = Path(args.output_dir).resolve()
    work = Path(args.work_dir).resolve()
    # No output operation may overwrite an actual source input.
    if out == case_path.parent or work == case_path.parent:
        raise ValueError('output-dir and work-dir must differ from the case input directory')
    task_path = Path(args.task).resolve() if args.task else case_path.parent / 'task.md'
    planned = {out / 'result.json', out / 'run_state.json', work / 'task_snapshot.txt'}
    if case_path in planned or task_path in planned:
        raise ValueError('planned output overlaps a case or task input')
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    try:
        case = json.loads(case_path.read_text(encoding='utf-8-sig'))
        if not isinstance(case, dict):
            raise ValueError('case JSON must be an object')
    except (OSError, ValueError) as exc:
        result = {'case_id': None, 'status': 'unable_to_determine', 'results': [],
                  'sources': [], 'uncertainty': ['case input unavailable or invalid: ' + str(exc)],
                  'changes': [], 'pending_contract_fields': []}
        save_json(out / 'result.json', result)
        return 2
    contract = copy.deepcopy(case.get('output_contract', {}))
    result = contract_skeleton(contract)
    pending = sorted(set(result) - {'case_id'})
    result['case_id'] = case.get('case_id')
    # Store diagnostics outside the contract namespace so user-defined fields stay untouched.
    diagnostics = {'status': 'partial', 'sources': [], 'uncertainty': [
        'Extraction is preliminary. The agent must read task.md, inspect evidence and complete the task.',
        'Null contract fields are unknown, not scientific findings.'
    ], 'changes': [], 'output_contract': contract, 'pending_contract_fields': pending,
       'case_file': str(case_path), 'artifacts': []}
    if result['case_id'] is None:
        diagnostics['uncertainty'].append('case_id is missing; do not invent an identifier.')
    # Put early partial state on disk before loading PDF dependencies.
    save_json(out / 'result.json', result)
    save_json(out / 'run_state.json', diagnostics)
    if task_path.is_file():
        task_text = task_path.read_text(encoding='utf-8-sig')
        (work / 'task_snapshot.txt').write_text(task_text, encoding='utf-8')
        diagnostics['task_file'] = str(task_path)
    else:
        diagnostics['uncertainty'].append('task.md was not found; supply --task if stored elsewhere.')
    paths, missing = resolve_pdfs(case, case_path, args.pdf)
    for item in missing:
        diagnostics['uncertainty'].append('Missing PDF: ' + item)
    if not paths:
        diagnostics['uncertainty'].append('No existing PDF located. Inspect environment/resources.yaml and pass --pdf explicitly.')
        diagnostics['status'] = 'unable_to_determine'
    try:
        from pdf_extract import parse_pdf
        dependency_error = None
    except ImportError as exc:
        dependency_error = str(exc)
        diagnostics['status'] = 'unable_to_determine'
        diagnostics['uncertainty'].append('Parser dependency unavailable: ' + dependency_error)
    password = os.environ.get(args.password_env) if args.password_env else None
    for index, path in enumerate(paths, 1):
        if dependency_error:
            break
        digest = hashlib.sha256(str(path).encode('utf-8')).hexdigest()[:8]
        artifact_dir = out / 'documents' / ('%02d_%s' % (index, digest))
        try:
            parsed = parse_pdf(path, artifact_dir, pages=args.pages, password=password,
                               render=args.render, max_pages=args.max_pages, ocr=args.ocr)
            diagnostics['sources'].append({'path': str(path), 'document': str(artifact_dir / 'document.json'),
                                            'status': parsed.get('status', 'unknown')})
            diagnostics['artifacts'].append(str(artifact_dir / 'document.md'))
            diagnostics['changes'].append({'action': 'extract_pdf', 'source': str(path),
                                           'artifact': str(artifact_dir / 'document.json')})
        except Exception as exc:
            diagnostics['uncertainty'].append('PDF failed: %s: %s: %s' % (path.name, type(exc).__name__, exc))
        save_json(out / 'run_state.json', diagnostics)
    diagnostics['elapsed_seconds'] = round(time.monotonic() - start, 3)
    # Add audit fields only when no contract field with the same name exists.
    # Existing contract fields remain null until the agent gives a task-specific value.
    closed_contract = isinstance(contract, dict) and contract.get('additionalProperties') is False
    for key in ['status', 'sources', 'uncertainty', 'changes']:
        if key not in result and not closed_contract:
            result[key] = copy.deepcopy(diagnostics[key])
    if 'results' not in result and not closed_contract:
        result['results'] = []
    save_json(out / 'result.json', result)
    save_json(out / 'run_state.json', diagnostics)
    print(json.dumps({'status': diagnostics['status'], 'result': str(out / 'result.json'),
                      'run_state': str(out / 'run_state.json'), 'documents': len(diagnostics['sources'])}, ensure_ascii=False))
    return 0 if diagnostics['sources'] else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', default='/input/case.json')
    parser.add_argument('--task', help='Defaults to task.md next to case.json')
    parser.add_argument('--pdf', action='append', help='Actual local PDF path; relative paths resolve beside case.json; repeat for multiple files')
    parser.add_argument('--output-dir', default='/app/output')
    parser.add_argument('--work-dir', default='/app/work')
    parser.add_argument('--pages', help='1-based physical page selection, e.g. 1-3,5')
    parser.add_argument('--max-pages', type=int, default=100)
    parser.add_argument('--render', action='store_true')
    parser.add_argument('--ocr', action='store_true')
    parser.add_argument('--password-env', help='Environment variable with PDF password (never written to artifacts)')
    args = parser.parse_args()
    if args.max_pages < 1:
        parser.error('--max-pages must be positive')
    return run(args)


if __name__ == '__main__':
    sys.exit(main())
