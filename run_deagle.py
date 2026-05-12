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


# %%
def worker(filename, item):


    if not os.path.exists(os.path.join("deagle_logs", os.path.splitext(filename)[0])):
        os.makedirs(os.path.join("deagle_logs", os.path.splitext(filename)[0]))
    if not os.path.exists(f"deagle_logs/{os.path.splitext(filename)[0]}/deagle"):
        os.system(f"cp ./deagle deagle_logs/{os.path.splitext(filename)[0]}")
    if not os.path.exists(f"deagle_logs/{os.path.splitext(filename)[0]}/deagle_exe"):
        os.system(
            f"cp ./deagle_exe deagle_logs/{os.path.splitext(filename)[0]}")
    if os.path.exists(
        f"/Data1/SVRaceBench/deagle_logs/{os.path.splitext(filename)[0]}/result.pkl"
    ):
        with open(
            f"/Data1/SVRaceBench/deagle_logs/{os.path.splitext(filename)[0]}/result.pkl",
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
    if os.path.exists(os.path.join("deagle_logs_old", os.path.splitext(filename)[0], "result.pkl")):
        with open(os.path.join("deagle_logs_old", os.path.splitext(filename)[0], "result.pkl"), "rb") as f:
            result = pickle.load(f)
        if result["race"] == "TIMEOUT":

            with open(
                f"/Data1/SVRaceBench/deagle_logs/{os.path.splitext(filename)[0]}/result.pkl",
                "wb",
            ) as f:
                pickle.dump(
                    {"race": "TIMEOUT", "races": [], "time_usage": 36000},
                    f,
                )
            print(
                "[{}] Timeout Finish {}.".format(
                    datetime.datetime.now(),
                    item["filename"],
                )
            )
            sys.stdout.flush()
            return {"race": "TIMEOUT", "races": [], "time_usage": 36000}, item
    try:
        with open(
            f"/Data1/SVRaceBench/deagle_logs/{os.path.splitext(filename)[0]}/code.c",
            "w",
        ) as f:
            f.write(item["code"])
        starttime = time.time()
        result = subprocess.run(
            [
                "timeout",
                "-s",
                "KILL",
                "36000s",
                "./deagle",
                "no-data-race.prp",
                f"/Data1/SVRaceBench/deagle_logs/{os.path.splitext(filename)[0]}/code.c",
            ],
            stdout=subprocess.PIPE,
            timeout=36000,
            cwd=f"/Data1/SVRaceBench/deagle_logs/{os.path.splitext(filename)[0]}",
        )
        endtime = time.time()
        with open(
            f"/Data1/SVRaceBench/deagle_logs/{os.path.splitext(filename)[0]}/deagle.log",
            "w",
        ) as f:
            f.write(result.stdout.decode("utf-8"))
        if result.stdout.decode("utf-8").strip().split("\n")[-1] in [
            "FAILED",
            "SUCCESSFUL",
        ]:
            races = []
            max_code_len = len(item["code"].split("\n"))
            if os.path.exists(
                f"/Data1/SVRaceBench/deagle_logs/{os.path.splitext(filename)[0]}/deagle.log"
            ):
                with open(
                    f"/Data1/SVRaceBench/deagle_logs/{os.path.splitext(filename)[0]}/deagle.log",
                    "r",
                ) as f:
                    for line in f:
                        match = re.search(
                            r"\[nodatarace.assertion.(\d+)\] No data races on variable (.*) between line (\d+) and line (\d+): FAILURE",
                            line,
                        )
                        if (
                            match
                            and int(match.group(3)) <= max_code_len
                            and int(match.group(4)) <= max_code_len
                        ):
                            races.append(
                                {
                                    "shared_variable": match.group(2),
                                    "lineA": int(match.group(3)),
                                    "lineB": int(match.group(4)),
                                }
                            )

            with open(
                f"/Data1/SVRaceBench/deagle_logs/{os.path.splitext(filename)[0]}/result.pkl",
                "wb",
            ) as f:
                pickle.dump(
                    {
                        "race": (
                            "Yes"
                            if result.stdout.decode("utf-8").strip().split("\n")[-1]
                            == "FAILED"
                            else "No"
                        ),
                        "races": races,
                        "time_usage": endtime-starttime,
                    },
                    f,
                )
        else:
            with open(
                f"/Data1/SVRaceBench/deagle_logs/{os.path.splitext(filename)[0]}/result.pkl",
                "wb",
            ) as f:
                pickle.dump(
                    {
                        "race": result.stdout.decode("utf-8").strip().split("\n")[-1],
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
            {
                "race": result.stdout.decode("utf-8").strip().split("\n")[-1],
                "races": [],
                "time_usage": endtime-starttime,
            },
            item,
        )
    except subprocess.TimeoutExpired:
        with open(
            f"/Data1/SVRaceBench/deagle_logs/{os.path.splitext(filename)[0]}/deagle.log",
            "w",
        ) as f:
            f.write("TIMEOUT")
        with open(
            f"/Data1/SVRaceBench/deagle_logs/{os.path.splitext(filename)[0]}/result.pkl",
            "wb",
        ) as f:
            pickle.dump(
                {"race": "TIMEOUT", "races": [], "time_usage": 36000},
                f,
            )
        print(
            "[{}] Timeout Finish {}.".format(
                datetime.datetime.now(),
                item["filename"],
            )
        )
        sys.stdout.flush()
        return {"race": "TIMEOUT", "races": [], "time_usage": 36000}, item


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
                        if isLocationCorrect(ground_label, prediction_label):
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


if __name__ == "__main__":

    dataset = getSVBench()
    dataset = getSVBench()
    dataset = list(filter(lambda x: x["label"] == 0, dataset))
    random.seed(42)
    dataset = list(random.sample(dataset, k=100))
    abort_count = 0
    l1_predictions = []
    l2_predictions_summary = []
    metric = evaluate.combine(["recall", "precision", "f1"])
    l1_labels = []
    l2_labels_summary = []
    pool = multiprocessing.Pool(16)
    if not os.path.exists("deagle_logs"):
        os.mkdir("deagle_logs")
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
            l1_labels.append(label)
            if (label == 1 and len(ans["races"]) > 0) or label == 0:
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
                            if isLocationCorrect(ground_label, prediction_label):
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
    # (
    #     passKRate,
    #     union_eval,
    #     intersection_eval,
    #     majority_eval,
    #     l2_summary,
    #     detected_races_maj,
    #     detected_races_int,
    #     detected_races_uni,
    # ) = getModelData("deagle_logs", dataset, 1)
    # print("PassK rate: {}".format(passKRate))
    # print("Majority statistics: " + str(majority_eval))
    # print("Intersection statistics: " + str(intersection_eval))
    # print("Union statistics: " + str(union_eval))
