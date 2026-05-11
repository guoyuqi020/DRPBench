# %%
import os

os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"
os.environ["HF_HOME"] = "/Data1/LLM-based/.cache/HuggingFace"

import numpy as np
import sys
from openai import InternalServerError, APIConnectionError, RateLimitError, APIStatusError
import traceback
from numpy import inf
import copy
import multiprocessing
import string
import random
from concurrent.futures import ThreadPoolExecutor
import tqdm
import pickle
import json
import configparser
from openai import OpenAI
from SVBench import (
    getSVBench,
    isLocationCorrect,
)
from typing import Dict, List
import evaluate
import time
import datetime



# %%
class LLMRaceDetector:
    def __init__(
        self, LLM, config_path="LLMconfig.ini", num_workers=4, peek=False
    ) -> None:
        self.prompts = {
            "detection": """
You are an expert at concurrent program design and data race detection. In the following, you will be given a program. You'll need to carefully look over the program to check whether it contains data race bugs. If it contains data race bugs, please locate them in line number pairs.\n\nThe data race bug is a bug that occurs when (1) two or more threads access a shared variable at the same time, and (2) at least one of the accesses is a write. Note that, two operations **cannot** execute at the same time when (1) both are atomical operations, (2) both are protected by the same mutex, (3) they are guarded by a semaphare which ensures the exclusive access of the shared variable, or (4) other mechanism that forbids the two operations to execute at the same time. \n\nThe program can use `__VERIFIER_atomic_begin()` and `__VERIFIER_atomic_end()` to mark the start and the end of an atomic zone. Besides, if the function name has the `__VERIFIER_atomic` prefix, the corresponding function should also be regarded as an atomic zone. All operations inside the atomic zone should be regarded as atomic.\n\nThe program can use `pthread_mutex_lock(&m)` and `pthread_mutex_unlock(&m)` to lock and unlock a mutex `m`. \n\nThe program can use `sem_wait()` and `sem_post()` to control semaphores; they do not lock or unlock mutexes. A semaphore holds an integer value. The `sem_wait()` is used to decrease the semaphore's value (typically by 1) to signal that the program wants to enter a critical section or use a resource. If the semaphore's value is greater than 0, `sem_wait()` decrements it and then proceeds. If the semaphore's value is 0, `sem_wait()` is blocked until the semaphore's value becomes greater than 0. The `sem_post` is used to increment the semaphore's value (typically by 1), indicating that a resource has been released.\n\nThe program can use `pthread_create()` to create a new thread and use `pthread_join()` to join the created thread. All the operations inside the new thread should happen after the `pthread_create()` site and before the `pthread_join()` site. \n\nThe program can use `pthread_cond_wait()` and `pthread_cond_signal()` to wait and signal a condition variable. It can also use `pthread_barrier_wait()` to wait for a barrier.\n\nThe program also uses `assume_abort_if_not()` as `assert()`. It can use `__VERIFIER_nondet_int()` to get a random integer. Besides, the indices of the lines are provided at the beginning of each line, e.g., "1:", to help locate the line numbers.\n\nYou can follow the following steps to detect the data race bugs:\n1. Read the program carefully and understand how the threads are created and joined.\n2. Check the shared variables and their accesses.\n3. Check the synchronization mechanisms (atomic zones, mutexes, semaphores, condition variables, etc.) and their usage.\n4. For each pair of accesses to the same shared variable, check whether they can constitute a data race.\n\nAfter thoroughly checking all potential data race bugs, please output the all the confirmed data races. If no data race is found, please answer an empty list. Please answer in the following JSON format (each race as one dict):\n\n```json\n{\n"races": [{"shared_variable": "the name of the same shared variable", "lineA": the line number of the first access in `int` format, "lineB": the line number of the second access in `int` format}, ...]\n}\n```
            """
        }
        self.LLM = LLM
        self.config = configparser.ConfigParser()
        self.config.read(config_path)
        self.client = OpenAI(
            api_key=self.config.get(self.LLM, "api_key"),
            base_url=self.config.get(self.LLM, "base_url"),
        )

        self.token_usage = [0, 0, 0, 0]  # (cached, missed, completion, query)
        self.num_workers = num_workers
        self.pool = ThreadPoolExecutor(self.num_workers)
        self.cached_msgs = set()
        self.request_count = [0, 0]
        self.peek = peek
        self.all_history=[]

    def removeJsonPrefixandSuffix(self, jsonstr):
        if "```json" in jsonstr and "```" in jsonstr[jsonstr.find("```json") + 7:]:
            return jsonstr[
                jsonstr.find("```json")
                + 7: jsonstr.find("```json")
                + 7
                + jsonstr[jsonstr.find("```json") + 7:].find("```")
            ]
        return jsonstr

    def getResponse(
        self,
        system_prompt,
        user_input,
        samples,
        cache,
        debug=False,
        overwrite=False,
        temperature=None
    ):
        msg = [
            {
                "role": "system",
                "content": system_prompt,
            },
            {"role": "user", "content": user_input},
        ]
        if str(msg) not in cache or overwrite is True:
            cache[str(msg)] = []
        tries = 0
        max_tries = 3 * (samples - len(cache[str(msg)]))
        while len(cache[str(msg)]) < samples and tries <= max_tries:
            # print("Round 1 ...")
            # print(system_prompt)
            tries += samples - len(cache[str(msg)])
            round1_features = [
                self.pool.submit(
                    self.client.chat.completions.create,
                    **{
                        **{
                            "model": self.LLM,
                            "messages": msg,
                            "stream": False,
                            # "max_tokens": 8*1024,
                            "timeout": 1200,
                            "extra_body":{
                                "reasoning": {"effort": "low", "enabled": False},
                            }
                        },
                        **({"temperature": temperature} if temperature is not None else {})
                    }
                )
                for seed in range(samples - len(cache[str(msg)]))
            ]
            self.request_count[0] += samples - len(cache[str(msg)])
            for item in round1_features:
                try:
                    response = item.result()
                except InternalServerError:
                    print("InternalServerError, retrying...")
                    time.sleep(5)
                    continue
                except APIConnectionError:
                    print("APIConnectionError, retrying...")
                    time.sleep(5)
                    continue
                except RateLimitError:
                    print("RateLimitError, retrying...")
                    time.sleep(1)
                    continue
                except APIStatusError:
                    print("APIStatusError, retrying...")
                    time.sleep(1)
                    continue
                except Exception as e:
                    print(e)
                    raise e
                if response.choices is None:
                    print("Response is None, retrying...")
                    continue
                self.request_count[1] += 1
                cache[str(msg)].append(response)
                self.all_history.append(response)
            if len(cache[str(msg)]) < samples:
                time.sleep(5)
        return (msg, cache[str(msg)][:samples])

    def printUsage(self):
        print(
            "Usage: {:.5f} {} wasted. {} prompt, {} completion, {} queries".format(
                (
                    int(self.token_usage[0])
                    * float(self.config.get(self.LLM, "cached"))
                    + int(self.token_usage[1])
                    * float(self.config.get(self.LLM, "missed"))
                    + int(self.token_usage[2])
                    * float(self.config.get(self.LLM, "output"))
                )
                / 1000000
                + int(self.token_usage[3]) *
                float(self.config.get(self.LLM, "fixed")),
                self.config.get(self.LLM, "currency"),
                self.token_usage[1],
                self.token_usage[2],
                self.token_usage[3],
            )
        )

    def dumpCache(self, history_cache, cache):
        if history_cache is not None and not self.peek:
            if not os.path.exists(os.path.dirname(history_cache)):
                os.makedirs(os.path.dirname(history_cache))
            with open(history_cache, "wb") as f:
                pickle.dump(cache, f)

    def baseline(self, case, samples, history_cache=None, temperature=None, is_finished=False):
        if history_cache is not None and os.path.exists(history_cache):
            with open(history_cache, "rb") as f:
                cache = pickle.load(f)
        else:
            cache = {}
        result = []
        token_usage = []
        have_sampled = 0
        need_sample = samples
        last_sampled = 0
        while need_sample > 0 and have_sampled < 3 * samples:
            have_sampled += need_sample
            _, response = self.getResponse(
                self.prompts["detection"],
                self.addLinePrefix(case["code"]),
                samples,
                cache,
                temperature
            )
            if not self.peek:
                self.dumpCache(history_cache, cache)
            for item in response:
                try:
                    json_response = json.loads(
                        self.removeJsonPrefixandSuffix(
                            item.choices[0].message.content)
                    )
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
                            json_response["races"][idx]["lineA"] = int(
                                json_item["lineA"]
                            )
                            json_response["races"][idx]["lineB"] = int(
                                json_item["lineB"]
                            )

                    if vaild_flag:
                        result.append(json_response)
                        token_usage.append(
                            [
                                0,
                                int(item.usage.prompt_tokens),
                                int(item.usage.completion_tokens),
                                1,
                            ]
                        )
                        need_sample -= 1
                except:
                    # print(item.choices[0].message.content)
                    pass
            last_sampled = len(response)
        if have_sampled >= 3*samples:
            print(
                "[{}] {} failed after {} samples".format(
                    datetime.datetime.now(), case["filename"], 10*samples
                )
            )
            result.append({"races": ["ERROR"]})
            token_usage.append([0, 0, 0, 0])
        elif is_finished:
            print(
                "[{}] {} finished successfully. {} requests were sent, {}({}) succeeded.".format(
                    datetime.datetime.now(),
                    case["filename"],
                    self.request_count[0],
                    self.request_count[1],
                    float(self.request_count[1])
                    / max(float(self.request_count[0]), 1.0),
                )
            )
        sys.stdout.flush()
        return result[:samples], token_usage

    def addLinePrefix(self, code):
        result = []
        line_code = code.split("\n")
        for idx, line in enumerate(line_code):
            result.append("{}: {}".format(idx + 1, line))
        return "\n".join(result)


# %%
# %%


def worker(worker_item, output_dir, samples, temperature=None):
    
    casename = os.path.splitext(worker_item["filename"])[0]
    save_path = os.path.join(output_dir, casename)
    if not os.path.exists(save_path):
        os.makedirs(save_path)
    if os.path.exists(os.path.join(save_path, "result.pkl")):
        with open(os.path.join(save_path, "result.pkl"), mode="rb") as f:
            all_result, all_token_usage, all_time_usage=pickle.load(f)
            print(
                f"Time Usage: {np.mean(all_time_usage)} seconds per sample for {worker_item['filename']}")
            sys.stdout.flush()
            return all_result, all_token_usage, worker_item
        
    tries = 0
    detector = LLMRaceDetector("Empty", num_workers=1)
    all_result = []
    all_token_usage = []
    all_time_usage = []
    all_history=[]
    for sample_idx in range(samples):
        try:
            
            tries += 1
            starttime = time.time()
            result, token_usage = detector.baseline(
                worker_item,
                1,
                history_cache=None,
                temperature=temperature,
                is_finished=(sample_idx == samples - 1),
            )
            all_history.append(detector.all_history)
            detector.all_history = []
            all_result.extend(result)
            all_token_usage.extend(token_usage)
            all_time_usage.append((time.time() - starttime) / tries)
        except KeyboardInterrupt as e:
            raise e
        except Exception as e:
            print("Exception: {}".format(worker_item["filename"]))
            traceback.print_exc()
            sys.stdout.flush()
            all_result.append({"races": ["ERROR"]})
            all_token_usage.append([0, 0, 0, 0])
            all_time_usage.append(0)
            all_history.append(detector.all_history)
            detector.all_history = []
    print(
        f"Time Usage: {np.mean(all_time_usage)} seconds per sample for {worker_item['filename']}")
    sys.stdout.flush()
    if not detector.peek:
        with open(os.path.join(save_path, "result.pkl"), mode="wb") as f:
            pickle.dump((all_result, all_token_usage, all_time_usage), f)
    # if not os.path.exists(save_path):
    #     os.makedirs(save_path)
    # with open(os.path.join(save_path, "result.pkl"), mode="wb") as f:
    #     pickle.dump(result, f)

    return all_result, all_token_usage, worker_item


# %%
if __name__ == "__main__":
    SAMPLES = 1
    pool = multiprocessing.Pool(8)
    OUTPUT_DIR = "./baseline_claude_sonnet4.5-thinking-no-race"
    dataset = getSVBench()
    dataset=list(filter(lambda x: x["label"] == 0, dataset))
    random.seed(42)
    dataset=list(random.sample(dataset, k=100))
    l1_predictions = [[] for i in range(SAMPLES)]
    metric = evaluate.combine(["accuracy"])
    l1_labels = [[] for i in range(SAMPLES)]
    l1_major = []
    l1_union = []
    l1_inter = []
    l1_greedy = []
    FPs=[]
    l2_count=[0]*SAMPLES
    futures = [
        pool.apply_async(
            worker,
            (pool_item, OUTPUT_DIR, SAMPLES, None),
        )
        for pool_item in dataset
    ]
    summary_usage = [[0, 0, 0, 0] for i in range(SAMPLES)]
    for idx, item in enumerate(tqdm.tqdm(futures, "Detecting races")):
        res, usage, case = item.get()
        casename = os.path.splitext(case["filename"])[0]
        save_path = os.path.join(OUTPUT_DIR, casename)
        summary_races = {}
        for res_idx in range(SAMPLES):
            if len(res) < res_idx + 1:
                print(f"{case["filename"]} has less than {res_idx + 1} samples, filling with ERROR")
                sys.stdout.flush()
            result = res[res_idx]
            for i in range(4):
                summary_usage[res_idx][i] += usage[res_idx][i]
            if isinstance(result, dict) and "races" in result:
                l1_predictions[res_idx].append(
                    1 if len(result["races"]) > 0 else 0)
            else:
                l1_predictions[res_idx].append(1 - case["label"])
            l1_labels[res_idx].append(case["label"])
            l2_count[res_idx]+= len(result["races"]) if isinstance(result, dict) and "races" in result else 0
            FPs.append((case["filename"], len(result["races"]) if isinstance(result, dict) and "races" in result else 0))
            sample_formated_races = set()
            for race_item in result["races"]:
                try:
                    formated_race = str([min(race_item["lineA"], race_item["lineB"]), max(
                        race_item["lineA"], race_item["lineB"])])
                    sample_formated_races.add(formated_race)
                except:
                    formated_race = "ERROR"
                sample_formated_races.add(formated_race)
            for formated_races in sample_formated_races:
                if not formated_race in summary_races:
                    summary_races[formated_race] = 0
                summary_races[formated_race] += 1
        major_races = set()
        union_races = set()
        inter_races = set()
        for race in summary_races:
            if summary_races[race] > SAMPLES / 2.0:
                major_races.add(race)
            union_races.add(race)
            if summary_races[race] == SAMPLES:
                inter_races.add(race)

        l1_major.append(
            1 if len(major_races) > 0 else 0
        )
        l1_union.append(
            1 if len(union_races) > 0 else 0
        )
        l1_inter.append(
            1 if len(inter_races) > 0 else 0
        )
    pool.terminate()
    for res_idx in range(SAMPLES):
        print("Result of sample {}:".format(res_idx))
        eval = metric.compute(
            predictions=l1_predictions[res_idx], references=l1_labels[res_idx]
        )
        print("L1 statistics: " + str(eval))
        print("L1P: "+str(np.sum(l1_predictions[res_idx])))
        print("L1N: "+str(len(l1_predictions[res_idx])-np.sum(l1_predictions[res_idx])))
        print("L2FP: "+str(l2_count[res_idx]))
    # eval = metric.compute(predictions=l1_major, references=l1_labels[0])
    # print("Majority vote: "+str(eval))
    # eval = metric.compute(predictions=l1_union, references=l1_labels[0])
    # print("Union vote: "+str(eval))
    # eval = metric.compute(predictions=l1_inter, references=l1_labels[0])
    # print("Intersection vote: "+str(eval))


# %%
