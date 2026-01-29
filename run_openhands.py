# %%
import datetime
import time
import evaluate
import subprocess
import os
from typing import Dict, List
from SVBench import (
    getSVBench,
    isLocationCorrect,
)
from openai import OpenAI
import configparser
import json
import pickle
import tqdm
from concurrent.futures import ThreadPoolExecutor
import random
import string
import multiprocessing
import copy
from numpy import inf
import traceback
from openai import InternalServerError
import sys
import numpy as np
from openhands.tools.terminal import TerminalTool
from openhands.tools.task_tracker import TaskTrackerTool
from openhands.tools.file_editor import FileEditorTool
import openhands
from openhands.sdk import (
    Agent,
    Conversation,
    Event,
    LLMConvertibleEvent,
    get_logger,
    AgentContext,
    Tool,
)
import shutil
from openhands.tools.preset import get_default_agent

os.environ["HF_ENDPOINT"] = "hf-mirror.com"
os.environ["HF_HOME"] = "/Data1/LLM-based/.cache/HuggingFace"
envs = os.environ
envs["LOG_ALL_EVENTS"] = "true"

# %%


class LLMRaceDetector:
    def __init__(
        self, LLM, config_path="LLMconfig.ini", num_workers=4, peek=False
    ) -> None:
        self.prompts = {
            "detection": """
You are an expert at concurrent program design and data race detection. In the following, you will be given a program. You'll need to carefully look over the program to check whether it contains data race bugs. If it contains data race bugs, please locate them in line number pairs.\n\nThe data race bug is a bug that occurs when (1) two or more threads access a shared variable at the same time, and (2) at least one of the accesses is a write. Note that, two operations **cannot** execute at the same time when (1) both are atomical operations, (2) both are protected by the same mutex, (3) they are guarded by a semaphare which ensures the exclusive access of the shared variable, or (4) other mechanism that forbids the two operations to execute at the same time. \n\nThe program can use `__VERIFIER_atomic_begin()` and `__VERIFIER_atomic_end()` to mark the start and the end of an atomic zone. Besides, if the function name has the `__VERIFIER_atomic` prefix, the corresponding function should also be regarded as an atomic zone. All operations inside the atomic zone should be regarded as atomic.\n\nThe program can use `pthread_mutex_lock(&m)` and `pthread_mutex_unlock(&m)` to lock and unlock a mutex `m`. \n\nThe program can use `sem_wait()` and `sem_post()` to control semaphores; they do not lock or unlock mutexes. A semaphore holds an integer value. The `sem_wait()` is used to decrease the semaphore's value (typically by 1) to signal that the program wants to enter a critical section or use a resource. If the semaphore's value is greater than 0, `sem_wait()` decrements it and then proceeds. If the semaphore's value is 0, `sem_wait()` is blocked until the semaphore's value becomes greater than 0. The `sem_post` is used to increment the semaphore's value (typically by 1), indicating that a resource has been released.\n\nThe program can use `pthread_create()` to create a new thread and use `pthread_join()` to join the created thread. All the operations inside the new thread should happen after the `pthread_create()` site and before the `pthread_join()` site. \n\nThe program can use `pthread_cond_wait()` and `pthread_cond_signal()` to wait and signal a condition variable. It can also use `pthread_barrier_wait()` to wait for a barrier.\n\nThe program also uses `assume_abort_if_not()` as `assert()`. It can use `__VERIFIER_nondet_int()` to get a random integer. Besides, the indices of the lines are provided at the beginning of each line, e.g., "1:", to help locate the line numbers.\n\nYou can follow the following steps to detect the data race bugs:\n1. Read the program carefully and understand how the threads are created and joined.\n2. Check the shared variables and their accesses.\n3. Check the synchronization mechanisms (atomic zones, mutexes, semaphores, condition variables, etc.) and their usage.\n4. For each pair of accesses to the same shared variable, check whether they can constitute a data race.\n\nAfter thoroughly checking all potential data race bugs, please output the all the confirmed data races. If no data race is found, please answer an empty list. Please answer in the following JSON format (each race as one dict):\n\n```json\n{\n"races": [{"shared_variable": "the name of the same shared variable", "lineA": the line number of the first access in `int` format, "lineB": the line number of the second access in `int` format}, ...]\n}\n```\nPlease write the answer JSON object into a `result.json` file in the current directory.
            """
        }
        self.LLM = LLM
        self.config = configparser.ConfigParser()
        self.config.read(config_path)
        self.client = OpenAI(
            api_key=self.config.get(self.LLM, "api_key"),
            base_url=self.config.get(self.LLM, "base_url"),
        )
        self.peek = peek
        self.agentLLM = openhands.sdk.LLM(
            model=f"openrouter/{self.LLM}",
            api_key=self.config.get(self.LLM, "api_key"),
            base_url=self.config.get(self.LLM, "base_url"),
        )
        self.agent = get_default_agent(llm=self.agentLLM, cli_mode=True)

    def conversation_callback_decorator(self, llm_messages):
        def conversation_callback(event: Event):
            if isinstance(event, LLMConvertibleEvent):
                llm_messages.append(event.to_llm_message())

        return conversation_callback

    def removeJsonPrefixandSuffix(self, jsonstr):
        if "```json" in jsonstr and "```" in jsonstr[jsonstr.find("```json") + 7 :]:
            return jsonstr[
                jsonstr.find("```json")
                + 7 : jsonstr.find("```json")
                + 7
                + jsonstr[jsonstr.find("```json") + 7 :].find("```")
            ]
        return jsonstr

    def getResponse(self, system_prompt, user_input, output_dir, task_name):
        if os.path.exists(os.path.join(output_dir, "result.json")):
            try:
                with open(os.path.join(output_dir, "result.json"), "r") as f:
                    json_response = json.load(f)
                return json_response
            except:
                return {"races":[]}
        if os.path.exists(os.path.join(output_dir, "agenthistory.pkl")):
            return {"races":[]}
        workspace_path = f"/Data1/AgentWorkspace2/workspace_{task_name}"
        if os.path.exists(workspace_path):
            shutil.rmtree(workspace_path)
        os.makedirs(workspace_path)
        with open(os.path.join(workspace_path, "code.c"), "w+") as f:
            f.write(user_input)
        llm_messages = []
        conversation = Conversation(
            agent=self.agent,
            callbacks=[self.conversation_callback_decorator(llm_messages)],
            workspace=workspace_path,
            max_iteration_per_run=50,
        )
        conversation.send_message(
            system_prompt
            + f"\nThe source code of the program is provided in the code.c file in the current directory ({workspace_path}). You have at most 50 iterations to finish the task. Remember to write your final answer in the result.json file in the current directory.\n"
        )
        conversation.run()
        shutil.copytree(
            workspace_path, os.path.join(f"{output_dir}/workspace_{task_name}"), dirs_exist_ok=True
        )
        if os.path.exists(os.path.join(workspace_path, "result.json")):
            shutil.copyfile(
                os.path.join(workspace_path, "result.json"),
                os.path.join(f"{output_dir}/result.json"),
            )
        shutil.rmtree(workspace_path)

        pickle.dump(
            [llm_messages, self.agentLLM.metrics.model_dump()],
            open(os.path.join(f"{output_dir}", f"agenthistory.pkl"), "wb+"),
        )
        json_response = {}
        try:
            with open(os.path.join(output_dir, "result.json"), "r") as f:
                json_response = json.load(f)
        except Exception as e:
            print(f"Failed to load json result from OpenHands: {e}")
            json_response={"races":[]}
        return json_response

    def addLinePrefix(self, code):
        result = []
        line_code = code.split("\n")
        for idx, line in enumerate(line_code):
            result.append("{}: {}".format(idx + 1, line))
        return "\n".join(result)

    def baseline(self, case, output_dir):
        result = []
        start_time = time.time()
        json_response = self.getResponse(
            self.prompts["detection"],
            case["code"],
            output_dir,
            os.path.basename(os.path.splitext(case["filename"])[0]),
        )
        end_time = time.time()
        try:
            vaild_flag = True
            if not isinstance(json_response["races"], list):
                vaild_flag = False
            if vaild_flag:

                for idx, json_item in enumerate(json_response["races"]):
                    if not isinstance(json_item, dict):
                        vaild_flag = False
                        break
                    json_response["races"][idx]["shared_variable"] = str(
                        json_item["shared_variable"]
                    )
                    json_response["races"][idx]["lineA"] = int(json_item["lineA"])
                    json_response["races"][idx]["lineB"] = int(json_item["lineB"])
        except:
            pass
        print(
            "[{}] {} finished in {} seconds.".format(
                datetime.datetime.now(),
                case["filename"],
                end_time - start_time,
            ),
        )

        sys.stdout.flush()
        return json_response


# %%
# %%


def worker(worker_item, output_dir):
    detector = LLMRaceDetector("google/gemini-3-flash-preview", num_workers=1)
    casename = os.path.splitext(worker_item["filename"])[0]
    save_path = os.path.join(output_dir, casename)
    result = detector.baseline(
        worker_item,
        save_path,
    )

    return result, worker_item


# %%
if __name__ == "__main__":
    SAMPLES = 1
    OUTPUT_DIR = "./openhands_gemini3"
    # if os.path.exists("agent_dataset.pkl"):
    #     dataset = pickle.load(open("agent_dataset.pkl", "rb"))
    #     pos_split = list(filter(lambda x: x["label"] == 1, dataset))
    #     neg_split = list(filter(lambda x: x["label"] == 0, dataset))
    #     print(
    #         "Positive cases: {}, Negative cases: {}".format(
    #             len(pos_split), len(neg_split)
    #         )
    #     )
    # else:
    #     dataset = getSVBench()
    #     pos_split = list(filter(lambda x: x["label"] == 1, dataset))
    #     neg_split = list(filter(lambda x: x["label"] == 0, dataset))
    #     random.seed(42)
    #     pos_split = random.sample(pos_split, 22)
    #     neg_split = random.sample(neg_split, 78)
    #     dataset = pos_split + neg_split
    #     pickle.dump(dataset, open("agent_dataset.pkl", "wb+"))
    dataset = getSVBench()
    dataset_pos = list(filter(lambda x: x["label"] == 1, dataset))
    random.seed(42)
    dataset_pos = list(random.sample(dataset_pos, k=100))

    dataset_neg = list(filter(lambda x: x["label"] == 0, dataset))
    random.seed(42)
    dataset_neg = list(random.sample(dataset_neg, k=100))
    
    # random.seed(42)
    # dataset_pos=list(random.sample(dataset_pos, k=20))
    # dataset_neg=list(random.sample(dataset_neg, k=20))
    dataset = dataset_pos + dataset_neg
    if not os.path.exists(OUTPUT_DIR):
        os.makedirs(OUTPUT_DIR)
    l1_predictions = [[] for i in range(SAMPLES)]
    l2_predictions_summary = [[] for i in range(SAMPLES)]
    metric = evaluate.combine(["recall", "precision", "f1"])
    l1_labels = [[] for i in range(SAMPLES)]
    l2_labels_summary = [[] for i in range(SAMPLES)]
    summary_usage = [[0, 0, 0, 0] for i in range(SAMPLES)]
    passK = []
    pool = multiprocessing.Pool(processes=1)
    futures = [pool.apply_async(worker, args=(item, OUTPUT_DIR)) for item in dataset]
    for idx, future_item in enumerate(tqdm.tqdm(futures, "Detecting races")):
        res_idx = 0
        result, case = futures[idx].get()
        print("Processing case {}: {}".format(idx, case["filename"]))

        casename = os.path.splitext(case["filename"])[0]
        save_path = os.path.join(OUTPUT_DIR, casename)
        if isinstance(result, dict) and "races" in result:
            l1_predictions[res_idx].append(1 if len(result["races"]) > 0 else 0)
        else:
            l1_predictions[res_idx].append(1 - case["label"])
        l1_labels[res_idx].append(case["label"])
        if case["race_label"] is not None or len(result["races"]) > 0:
            ground_label_hit = set()
            prediction_label_hit = set()
            l2_labels = []
            l2_predictions = []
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
            l2_labels += [1] * len(ground_label_hit)
            l2_predictions += [1] * len(ground_label_hit)
            if case["race_label"] is not None:
                l2_labels += [1] * (len(case["race_label"]) - len(ground_label_hit))
                l2_predictions += [0] * (
                    len(case["race_label"]) - len(ground_label_hit)
                )
            l2_labels += [0] * (len(result["races"]) - len(prediction_label_hit))
            l2_predictions += [1] * (len(result["races"]) - len(prediction_label_hit))
            l2_labels_summary[res_idx] += l2_labels
            l2_predictions_summary[res_idx] += l2_predictions
    pool.close()
    pool.join()
    for res_idx in range(SAMPLES):
        print("Result of sample {}:".format(res_idx))
        eval = metric.compute(
            predictions=l1_predictions[res_idx], references=l1_labels[res_idx]
        )
        print(eval)
        print("L1 statistics: " + str(eval))
        eval2 = metric.compute(
            predictions=l2_predictions_summary[res_idx],
            references=l2_labels_summary[res_idx],
        )
        print("L2 statistics (all): {}".format(eval2))
        L2TP = int(eval2["precision"] * np.sum(l2_predictions_summary[res_idx]))
        L2FP = np.sum(l2_predictions_summary[res_idx]) - L2TP
        L2FN = np.sum(l2_labels_summary[res_idx]) - L2TP
        print("L2TP: " + str(L2TP))
        print("L2FP: " + str(L2FP))
        print("L2FN: " + str(L2FN))


# %%
