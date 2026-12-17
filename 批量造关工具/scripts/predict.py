"""One isolated process per simulation batch. No imports from other tools."""
import base64
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent/'predictor/scripts'))
import sources
import simulation
import statistics_trace as trace
from scenario_inputs import Parameters, Entry

METRICS = ('mean_cost','naked_win_rate','mean_duration_seconds','failure_dead_end_progress_percent',
           'failure_fuuu','failure_fuuu_samples','first_full','high_pressure_count','mean_prop_uses',
           'mean_revives','mean_unlimited_space_cost','mean_full_bags','production_model','assisted_win_rate','mean_clicks',
           'mean_first_full_progress','mean_life_cost','mean_tool_cost','mean_revive_cost','win_fuuu')


def predict(request):
    model = json.loads(sources.model_path().read_bytes())
    board = sources.parse_level_bytes(base64.b64decode(request['raw']))
    engine = simulation.build_engine(model,config_directory=Path(request['root']))
    rows = []
    for task in request['tasks']:
        trace.reset()
        params = Parameters(*task['values'])
        entry = Entry(board.template_id,task['slot'],params,level_index=task['level'],fuuu=task['strategy'])
        result = engine(board,entry,params,task['trials'],task['entropy'])
        rows.append(dict({k:result.get(k) for k in METRICS}, code=str(params), bins=trace.bins.copy(),
                         firstDead=sum(trace.dead)/len(trace.dead) if trace.dead else None,
                         model=result.get('production_model') or model['production_model']))
    return rows


if __name__ == '__main__':
    try:
        print(json.dumps(predict(json.load(sys.stdin)),allow_nan=False))
    except (ValueError, KeyError, OSError) as exc:
        print(json.dumps({'error':str(exc)}))
