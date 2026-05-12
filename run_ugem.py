# %%
import os
os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"
import sys
import datetime
import time
import json
import numpy as np
import re
import pickle
import shutil
import multiprocessing
import tqdm
import evaluate

import subprocess
from SVBench import getSVBench, isLocationCorrect, getRandomStr
import random



# %%
import xml.etree.ElementTree as ET

def extract_witness_chain(file_path):
    # 自动处理命名空间
    tree = ET.parse(file_path)
    root = tree.getroot()
    
    # 获取命名空间 (通常是 http://graphml.graphdrawing.org/xmlns)
    ns = {'g': root.tag.split('}')[0].strip('{')} if '}' in root.tag else {}

    # 1. 提取所有边的数据
    # 边（Edge）连接了节点，并携带了执行时的 threadId 和 startline
    edges = []
    for edge in root.findall('.//g:edge', ns):
        source = edge.get('source')
        target = edge.get('target')
        
        # 提取内部的 data 标签
        data_dict = {}
        for data in edge.findall('g:data', ns):
            key = data.get('key')
            data_dict[key] = data.text
            
        edges.append({
            'source': source,
            'target': target,
            'threadId': data_dict.get('threadId', 'N/A'),
            'startline': data_dict.get('startline', 'N/A'),
            'code': data_dict.get('sourcecode', '').strip()
        })

    # 2. 按照链条顺序排序
    # 在 Witness Graph 中，通常从 N0 开始顺藤摸瓜
    ordered_chain = []
    current_node = None
    
    # 寻找入口节点 (entry=true)
    for node in root.findall('.//g:node', ns):
        is_entry = False
        for data in node.findall('g:data', ns):
            if data.get('key') == 'entry' and data.text == 'true':
                is_entry = True
                break
        if is_entry:
            current_node = node.get('id')
            break

    # 沿着边依次追踪
    while True:
        # 寻找以当前节点为起点的边
        next_edge = next((e for e in edges if e['source'] == current_node), None)
        if not next_edge:
            break
        
        ordered_chain.append(next_edge)
        current_node = next_edge['target']

    return ordered_chain

# %%
def worker(filename, item):


    if not os.path.exists(os.path.join("ugem_logs", os.path.splitext(filename)[0])):
        os.makedirs(os.path.join("ugem_logs", os.path.splitext(filename)[0]))
    if os.path.exists(
        f"/Data1/SVRaceBench/ugem_logs/{os.path.splitext(filename)[0]}/result.pkl"
    ):
        with open(
            f"/Data1/SVRaceBench/ugem_logs/{os.path.splitext(filename)[0]}/result.pkl",
            "rb",
        ) as f:
            try:
                result = pickle.load(f)
            except Exception as e:
                print(f"Load failed {item["filename"]}")
                sys.stdout.flush()
                raise e
            print(
                "[{}] Finish {}.".format(
                    datetime.datetime.now(),
                    item["filename"],
                )
            )
            sys.stdout.flush()
            return result, item
    try:
        with open(
            f"/Data1/SVRaceBench/ugem_logs/{os.path.splitext(filename)[0]}/code.c",
            "w",
        ) as f:
            f.write(item["code"])
        starttime = time.time()
        if not os.path.exists(
            f"/Data1/SVRaceBench/ugem_logs/{os.path.splitext(filename)[0]}/witness"
        ):
            os.makedirs(
                f"/Data1/SVRaceBench/ugem_logs/{os.path.splitext(filename)[0]}/witness"
            )
        result = subprocess.run(
            [
                "python3",
                "/Data1/SVRaceBench/UGemCutter-linux/Ultimate.py",
                "--spec",
                "/Data1/SVRaceBench/sv-benchmarks/c/properties/no-data-race.prp",
                "--file",
                f"/Data1/SVRaceBench/ugem_logs/{os.path.splitext(filename)[0]}/code.c",
                "--architecture",
                "32bit",
                "--witness-dir",
                f"/Data1/SVRaceBench/ugem_logs/{os.path.splitext(filename)[0]}/witness",
            ],
            stdout=subprocess.PIPE,
            timeout=600,
            cwd=f"/Data1/SVRaceBench/ugem_logs/{os.path.splitext(filename)[0]}",
        )
        endtime = time.time()
        rawoutput=result.stdout.decode("utf-8")
        with open(
            f"/Data1/SVRaceBench/ugem_logs/{os.path.splitext(filename)[0]}/ugem.log",
            "w",
        ) as f:
            f.write(rawoutput)
        
        if rawoutput.strip().split("\n")[-1] in [
            "TRUE",
            "FALSE(DATA-RACE)"
        ]:
            races = []
            max_code_len = len(item["code"].split("\n"))
            valid_line_chain=[]
            if os.path.exists(
                f"/Data1/SVRaceBench/ugem_logs/{os.path.splitext(filename)[0]}/witness/witness.graphml"
            ):
                chain = extract_witness_chain(
                    f"/Data1/SVRaceBench/ugem_logs/{os.path.splitext(filename)[0]}/witness/witness.graphml"
                )
                # find the last two node in chain that have differernt threadId and record the line number
                lastidx=None
                for i in range(len(chain)-1, -1, -1):
                    if chain[i]["threadId"] != chain[-1]["threadId"]:
                        lastidx=i
                        break  
                if lastidx is not None and int(chain[lastidx]["startline"]) <= max_code_len and int(chain[-1]["startline"]) <= max_code_len:
                    races=[{"lineA": int(chain[lastidx]["startline"]), "lineB":int(chain[-1]["startline"])}]
            
            
            with open(
                f"/Data1/SVRaceBench/ugem_logs/{os.path.splitext(filename)[0]}/result.pkl",
                "wb",
            ) as f:
                pickle.dump(
                    {
                        "race": (
                            "Yes"
                            if len(races)>0
                            else "No"
                        ),
                        "races": races,
                        "time_usage": endtime-starttime,
                    },
                    f,
                )
        else:
            with open(
                f"/Data1/SVRaceBench/ugem_logs/{os.path.splitext(filename)[0]}/result.pkl",
                "wb",
            ) as f:
                pickle.dump(
                    {
                        "race": "Unknown",
                        "races": [],
                        "time_usage": endtime-starttime,
                    },
                    f,
                )
        print(
            "[{}] Finish {}.".format(
                datetime.datetime.now(),
                item["filename"],
            )
        )
        sys.stdout.flush()
        return (
            pickle.load(open(
                f"/Data1/SVRaceBench/ugem_logs/{os.path.splitext(filename)[0]}/result.pkl",
                "rb",
            )),
            item,
        )
    except subprocess.TimeoutExpired:
        with open(
            f"/Data1/SVRaceBench/ugem_logs/{os.path.splitext(filename)[0]}/ugem.log",
            "w",
        ) as f:
            f.write("TIMEOUT")
        with open(
            f"/Data1/SVRaceBench/ugem_logs/{os.path.splitext(filename)[0]}/result.pkl",
            "wb",
        ) as f:
            pickle.dump(
                {"race": "TIMEOUT", "races": [], "time_usage": 600},
                f,
            )
        print(
            "[{}] Timeout Finish {}.".format(
                datetime.datetime.now(),
                item["filename"],
            )
        )
        sys.stdout.flush()
        return {"race": "TIMEOUT", "races": [], "time_usage": 600}, item


def getPredsandLabels(result, case):
    labels = []
    predictions = []
    ground_label_hit = set()
    prediction_label_hit = set()
    if case["race_label"] is not None or len(result["races"]) > 0:
        if case["race_label"] is not None:
            for ground_label in case["race_label"]:
                for prediction_label in result["races"]:
                    try:
                        if isLocationCorrect(ground_label, prediction_label,allow_noname=True):
                            ground_label_hit.add(str(ground_label))
                            prediction_label_hit.add(str(prediction_label))
                    except:
                        print(
                            "ERROR: {} {} {}".format(
                                ground_label,
                                prediction_label,
                                type(prediction_label),
                            )
                        )
        labels += [1] * len(ground_label_hit)
        predictions += [1] * len(ground_label_hit)
        if case["race_label"] is not None:
            labels += [1] * (len(case["race_label"]) - len(ground_label_hit))
            predictions += [0] * \
                (len(case["race_label"]) - len(ground_label_hit))
        labels += [0] * (len(result["races"]) - len(prediction_label_hit))
        predictions += [1] * (len(result["races"]) - len(prediction_label_hit))
    return predictions, labels


def getModelData(model, dataset, max_samples=np.inf):
    passK_summary = 0
    union_labels_summary = []
    union_predictions_summary = []
    intersection_labels_summary = []
    intersection_predictions_summary = []
    majority_labels_summary = []
    majority_predictions_summary = []
    l2_labels_summary = []
    l2_predictions_summary = []
    detected_races_maj = set()
    detected_races_int = set()
    detected_races_uni = set()
    for case in dataset:
        casename = os.path.splitext(case["filename"])[0]
        with open(f"{model}/{casename}/result.pkl", "rb") as f:
            res = pickle.load(f)
        voting_count = dict()
        passK = False
        res = [res]
        for res_idx, result in enumerate(res):
            if res_idx >= max_samples:
                break
            single_sample_set = set()
            if len(l2_labels_summary) <= res_idx:
                l2_labels_summary.append([])
                l2_predictions_summary.append([])
            l2_predictions, l2_labels = getPredsandLabels(result, case)
            if l2_predictions == l2_labels:
                passK = True
            l2_labels_summary[res_idx] += l2_labels
            l2_predictions_summary[res_idx] += l2_predictions
            for item in result["races"]:
                str_race = json.dumps(
                    {
                        "lineA": min(int(item["lineA"]), int(item["lineB"])),
                        "lineB": max(int(item["lineA"]), int(item["lineB"])),
                    }
                )
                if str_race not in single_sample_set:
                    single_sample_set.add(str_race)
                else:
                    continue
                if str_race not in voting_count:
                    voting_count[str_race] = 0
                voting_count[str_race] += 1
        if passK is True:
            passK_summary += 1
        race_union = {"races": list(
            map(lambda x: json.loads(x), voting_count.keys()))}
        predictions, labels = getPredsandLabels(race_union, case)
        union_labels_summary += labels
        union_predictions_summary += predictions

        race_intersection = {
            "races": list(
                map(
                    lambda x: json.loads(x),
                    filter(
                        lambda x: voting_count[x] == min(
                            len(res), max_samples),
                        voting_count.keys(),
                    ),
                )
            )
        }
        predictions, labels = getPredsandLabels(race_intersection, case)
        intersection_labels_summary += labels
        intersection_predictions_summary += predictions
        race_majority = {
            "races": list(
                map(
                    lambda x: json.loads(x),
                    filter(
                        lambda x: voting_count[x]
                        > float(min(len(res), max_samples)) / 2,
                        voting_count.keys(),
                    ),
                )
            )
        }
        predictions, labels = getPredsandLabels(race_majority, case)
        majority_labels_summary += labels
        majority_predictions_summary += predictions
        for race in race_majority["races"]:
            detected_races_maj.add(
                json.dumps([case["filename"], race["lineA"], race["lineB"]])
            )
        for race in race_intersection["races"]:
            detected_races_int.add(
                json.dumps([case["filename"], race["lineA"], race["lineB"]])
            )
        for race in race_union["races"]:
            detected_races_uni.add(
                json.dumps([case["filename"], race["lineA"], race["lineB"]])
            )
    union_eval = metric.compute(
        predictions=union_predictions_summary, references=union_labels_summary
    )
    intersection_eval = metric.compute(
        predictions=intersection_predictions_summary,
        references=intersection_labels_summary,
    )
    majority_eval = metric.compute(
        predictions=majority_predictions_summary, references=majority_labels_summary
    )
    l2_eval = []
    for idx in range(len(l2_predictions_summary)):
        l2_eval.append(
            metric.compute(
                predictions=l2_predictions_summary[idx],
                references=l2_labels_summary[idx],
            )
        )
    l2_summary = dict()
    for key in ["recall", "precision", "f1"]:
        l2_summary[key] = sorted([l2_eval[i][key]
                                 for i in range(len(l2_eval))])

    return (
        float(passK_summary) / len(dataset),
        union_eval,
        intersection_eval,
        majority_eval,
        l2_summary,
        detected_races_maj,
        detected_races_int,
        detected_races_uni,
    )

# %%
if __name__ == "__main__":

    dataset = getSVBench()
    dataset = list(filter(lambda x: x["label"] == 1, dataset))
    random.seed(42)
    dataset = list(random.sample(dataset, k=100))
    abort_count = 0
    l1_predictions = []
    l2_predictions_summary = []
    metric = evaluate.combine(["recall", "precision", "f1"])
    l1_labels = []
    l2_labels_summary = []
    pool = multiprocessing.Pool(16)
    if not os.path.exists("ugem_logs"):
        os.mkdir("ugem_logs")
    futures = [pool.apply_async(worker, (item["filename"], item))
               for item in dataset]
    l2_statistics = {}
    real_TP_count = 0
    for item in tqdm.tqdm(futures, "Running Deagle"):
        ans, case = item.get()
        label = case["label"]
        filename = case["filename"]
        if ans["race"] in ["FAILED", "SUCCESSFUL", "Yes", "No"]:
            l1_labels.append(label)
            l1_predictions.append(1 if ans["race"] in ["FAILED", "Yes"] else 0)
        else:
            abort_count += 1
            print(case["filename"]+": ABORT")
            l1_labels.append(label)
            if  ans["race"]=="UNKNOWN":
                l1_predictions.append(0)
            elif (label == 1 and len(ans["races"]) > 0) or label == 0:
                l1_predictions.append(label)
            else:
                l1_predictions.append(1 - label)
        if case["race_label"] is not None or len(ans["races"]) > 0:
            ground_label_hit = set()
            prediction_label_hit = set()
            l2_labels = []
            l2_predictions = []
            if case["race_label"] is not None:
                for ground_label in case["race_label"]:
                    for prediction_label in ans["races"]:
                        try:
                            if isLocationCorrect(ground_label, prediction_label,allow_noname=True):
                                ground_label_hit.add(str(ground_label))
                                prediction_label_hit.add(str(prediction_label))
                        except:
                            print(
                                "ERROR: {} {} {}".format(
                                    ground_label,
                                    prediction_label,
                                    type(prediction_label),
                                )
                            )
            if len(ground_label_hit) > 0:
                real_TP_count += 1
            l2_labels += [1] * len(ground_label_hit)
            l2_predictions += [1] * len(ground_label_hit)
            if case["race_label"] is not None:
                l2_labels += [1] * \
                    (len(case["race_label"]) - len(ground_label_hit))
                l2_predictions += [0] * (
                    len(case["race_label"]) - len(ground_label_hit)
                )
            l2_labels += [0] * (len(ans["races"]) - len(prediction_label_hit))
            for race in ans["races"]:
                if not str(race) in prediction_label_hit:
                    print("Find a potential false positive", case["filename"], race)
            l2_predictions += [1] * \
                (len(ans["races"]) - len(prediction_label_hit))
            if len(ans["races"]) - len(prediction_label_hit) > 0:
                for prediction_label in ans["races"]:
                    if str(prediction_label) not in prediction_label_hit:
                        print(case["filename"], prediction_label)
            l2_labels_summary += l2_labels
            l2_predictions_summary += l2_predictions

    pool.terminate()
    eval2 = metric.compute(
        predictions=l2_predictions_summary, references=l2_labels_summary
    )
    print("L2 statistics: {}".format(eval2))
    L2TP = int(eval2["precision"] * np.sum(l2_predictions_summary))
    L2FP = np.sum(l2_predictions_summary) - L2TP
    L2FN = np.sum(l2_labels_summary) - L2TP
    print("L2TP: " + str(L2TP))
    print("L2FP: " + str(L2FP))
    print("L2FN: " + str(L2FN))
    print(f"ABORT count: {abort_count}")

