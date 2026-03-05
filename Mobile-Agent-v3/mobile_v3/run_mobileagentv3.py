import os
import uuid
import json
import time
import argparse
import re
from PIL import Image
from datetime import datetime

from utils.mobile_agent_e import (
    InfoPool, 
    Manager, 
    Executor, 
    Notetaker, 
    ActionReflector,
    INPUT_KNOW
)
import utils.controller as controller
from utils.call_mobile_agent_e import GUIOwlWrapper

def _capture_screenshot_with_retry(controller_obj, image_path, retries=5, wait_seconds=5):
    for _ in range(retries):
        if controller_obj.get_screenshot(image_path):
            return True
        print("Get screenshot failed, retry.")
        time.sleep(wait_seconds)
    return False


def _parse_bool_flag(value):
    if isinstance(value, bool):
        return value
    normalized = value.strip().lower()
    if normalized in {"1", "true", "t", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "f", "no", "n", "off"}:
        return False
    raise argparse.ArgumentTypeError(f"Invalid boolean value: {value}")


def _plan_marks_finished(plan_text, last_action):
    plan_lower = (plan_text or "").lower()
    if "finished" not in plan_lower:
        return False, None

    if "answer" in plan_lower:
        last_action_name = ""
        if isinstance(last_action, dict):
            last_action_name = str(last_action.get("action", "")).lower()
        if last_action_name != "answer":
            return False, "Manager mentions 'Finished' but plan still requires `answer`, continue to operator."

    if re.search(r"\d+\.\s", plan_lower) and "answer" not in plan_lower:
        return True, "Manager plan indicates task is finished."
    if "finished" in plan_lower and "answer" not in plan_lower:
        return True, "Manager plan indicates task is finished."
    return False, None


def _serialize_messages_for_log(messages, run_dir):
    if not messages:
        return []

    serialized = []
    for message in messages:
        role = message.get("role", "user")
        content_out = []
        for item in message.get("content", []):
            if "text" in item or item.get("type") == "text":
                content_out.append({
                    "type": "text",
                    "text": item.get("text", ""),
                })
                continue

            if "image" in item:
                image_url = item.get("image", "")
            elif item.get("type") == "image_url":
                image_url = item.get("image_url", {}).get("url", "")
            else:
                continue

            if isinstance(image_url, str) and image_url and not image_url.startswith("data:image"):
                rel_path = os.path.relpath(image_url, start=run_dir) if os.path.isabs(image_url) else image_url
                image_url_for_log = rel_path.replace("\\", "/")
            else:
                image_url_for_log = image_url

            content_out.append({
                "type": "image_url",
                "image_url": {"url": image_url_for_log},
            })

        serialized.append({
            "role": role,
            "content": content_out,
        })
    return serialized


def run_instruction(
    adb_path,
    hdc_path,
    api_key,
    base_url,
    model,
    instruction,
    add_info,
    coor_type,
    if_notetaker,
    max_step=25,
    log_path="./logs",
    single_step_only=False,
):
    if adb_path and hdc_path:
        raise ValueError("adb_path and hdc_path cannot be provided at the same time. Please specify only one of them.")
    if adb_path:
        from utils.android_controller import AndroidController
        controller = AndroidController(adb_path)
    else:
        from utils.harmonyos_controller import HarmonyOSController
        controller = HarmonyOSController(hdc_path)

    if not os.path.exists(log_path):
        os.mkdir(log_path)
    
    now = datetime.now()
    time_str = now.strftime("%Y%m%d_%H%M%S")
    save_path = f"{log_path}/{time_str}_{instruction[:10]}"
    os.mkdir(save_path)
    image_save_path = os.path.join(save_path, "images")
    os.mkdir(image_save_path)
    task_result_path = os.path.join(save_path, "task_result.json")

    info_pool = InfoPool(
        additional_knowledge_manager=add_info,
        additional_knowledge_executor=INPUT_KNOW,
        err_to_manager_thresh=2
    )
    
    vllm = GUIOwlWrapper(api_key, base_url, model)
    manager = Manager()
    executor = Executor()
    notetaker = Notetaker()
    action_reflector = ActionReflector()
    message_manager, message_operator, message_reflector, message_notekeeper = None, None, None, None
    info_pool.instruction = instruction
    run_start_time = time.perf_counter()
    step_timings = []

    def _timing_summary():
        total_elapsed = time.perf_counter() - run_start_time
        step_count = len(step_timings)
        if step_count > 0:
            step_llm_latencies = [item["llm_total"] for item in step_timings]
            avg_step_latency = sum(step_llm_latencies) / step_count
            min_step_latency = min(step_llm_latencies)
            max_step_latency = max(step_llm_latencies)
            total_llm_elapsed = sum(step_llm_latencies)
        else:
            avg_step_latency = 0.0
            min_step_latency = 0.0
            max_step_latency = 0.0
            total_llm_elapsed = 0.0
        return {
            "total_elapsed_sec": round(total_elapsed, 3),
            "total_llm_elapsed_sec": round(total_llm_elapsed, 3),
            "step_count": step_count,
            "avg_step_llm_latency_sec": round(avg_step_latency, 3),
            "min_step_llm_latency_sec": round(min_step_latency, 3),
            "max_step_llm_latency_sec": round(max_step_latency, 3),
        }

    def _print_timing_summary(status):
        summary = _timing_summary()
        print(
            f"[TimingSummary] status={status} total={summary['total_elapsed_sec']:.3f}s "
            f"llm_total={summary['total_llm_elapsed_sec']:.3f}s steps={summary['step_count']}"
        )
        print(
            f"[TimingSummary] step_llm_latency avg={summary['avg_step_llm_latency_sec']:.3f}s "
            f"min={summary['min_step_llm_latency_sec']:.3f}s max={summary['max_step_llm_latency_sec']:.3f}s"
        )

    def _finalize_task_result(hit_step_limit, status, error=None, answer=None):
        current_time = datetime.now()
        formatted_time = current_time.strftime("%Y-%m-%d %H:%M:%S.%f")
        task_result_data = {
            "goal": instruction,
            "finish_dtime": formatted_time,
            "status": status,
            "hit_step_limit": float(hit_step_limit),
        }
        task_result_data.update(_timing_summary())
        if error:
            task_result_data["error"] = error
        if answer is not None:
            task_result_data["answer"] = answer
        with open(task_result_path, 'w', encoding='utf-8') as json_file:
            json.dump(task_result_data, json_file, ensure_ascii=False, indent=4)
        _print_timing_summary(status)

    def _write_step_log(log_file, name, messages, response, step_id):
        message_data = {
            "name": name,
            "messages": _serialize_messages_for_log(messages, save_path),
            "response": response,
            "step_id": step_id,
        }
        with open(log_file, 'w', encoding='utf-8') as json_file:
            json.dump(message_data, json_file, ensure_ascii=False, indent=4)

    max_steps_to_run = 1 if single_step_only else max_step
    for step in range(max_steps_to_run):
        step_start_time = time.perf_counter()
        llm_total_time = 0.0
        step_timing_recorded = False

        def _extract_token_usage(raw_response):
            usage = getattr(raw_response, "usage", None) if raw_response is not None else None
            if usage is None:
                return None, None, None
            if isinstance(usage, dict):
                return (
                    usage.get("prompt_tokens"),
                    usage.get("completion_tokens"),
                    usage.get("total_tokens"),
                )
            return (
                getattr(usage, "prompt_tokens", None),
                getattr(usage, "completion_tokens", None),
                getattr(usage, "total_tokens", None),
            )

        def _llm_timing(phase, started_at, raw_response):
            nonlocal llm_total_time
            elapsed = time.perf_counter() - started_at
            llm_total_time += elapsed
            prompt_tokens, completion_tokens, total_tokens = _extract_token_usage(raw_response)
            print(
                f"[Timing] step={step+1} phase={phase} llm={elapsed:.3f}s "
                f"prompt_tokens={prompt_tokens} completion_tokens={completion_tokens} total_tokens={total_tokens}"
            )

        def _record_step_timing():
            nonlocal step_timing_recorded
            if step_timing_recorded:
                return
            step_total = time.perf_counter() - step_start_time
            non_llm = max(0.0, step_total - llm_total_time)
            step_timings.append({
                "step": step + 1,
                "total": step_total,
                "llm_total": llm_total_time,
                "non_llm": non_llm,
            })
            print(
                f"[Timing] step={step+1} total={step_total:.3f}s "
                f"llm_total={llm_total_time:.3f}s non_llm={non_llm:.3f}s"
            )
            step_timing_recorded = True
        if step == max_step:
            _record_step_timing()
            _finalize_task_result(hit_step_limit=1.0, status="max_step_limit")
            break
        
        if step == 0:
            current_time = datetime.now()
            formatted_time = current_time.strftime(f'%Y-%m-%d-{current_time.hour * 3600 + current_time.minute * 60 + current_time.second}-{str(uuid.uuid4().hex[:8])}')
            local_image_dir = os.path.join(image_save_path, f"screenshot_{formatted_time}.png")
        else:
            local_image_dir = local_image_dir2
        
        if not _capture_screenshot_with_retry(controller, local_image_dir):
            _record_step_timing()
            _finalize_task_result(
                hit_step_limit=1.0,
                status="failed_screenshot",
                error=f"Failed to capture screenshot after retries: {local_image_dir}",
            )
            raise RuntimeError(f"Failed to capture screenshot after retries: {local_image_dir}")
        
        width, height = Image.open(local_image_dir).size
        
        info_pool.error_flag_plan = False
        err_to_manager_thresh = info_pool.err_to_manager_thresh
        if len(info_pool.action_outcomes) >= err_to_manager_thresh:
            # check if the last err_to_manager_thresh actions are all errors
            latest_outcomes = info_pool.action_outcomes[-err_to_manager_thresh:]
            count = 0
            for outcome in latest_outcomes:
                if outcome in ["B", "C"]:
                    count += 1
            if count == err_to_manager_thresh:
                info_pool.error_flag_plan = True

        skip_manager = False
        ## if previous action is invalid, skip the manager and try again first ##
        if not info_pool.error_flag_plan and len(info_pool.action_history) > 0:
            if info_pool.action_history[-1]['action'] == 'invalid':
                skip_manager = True
        
        output_planning = (
            "### Thought ### Skip manager because previous operator output is invalid.\n"
            f"### Historical Operations ### {info_pool.completed_plan}\n"
            f"### Plan ### {info_pool.plan}"
        )
        raw_response = {"skipped": True}
        if not skip_manager:
            print("\n### Manager ... ###\n")
            prompt_planning = manager.get_prompt(info_pool)
            llm_start = time.perf_counter()
            output_planning, message_manager, raw_response = vllm.predict_mm(
                prompt_planning,
                [local_image_dir]
            )
            _llm_timing("manager", llm_start, raw_response)
        
        message_save_path = os.path.join(save_path, f"step_{step+1}")
        os.mkdir(message_save_path)
        message_file = os.path.join(message_save_path, "manager.json")
        _write_step_log(
            log_file=message_file,
            name="manager",
            messages=message_manager,
            response=output_planning,
            step_id=step + 1,
        )

        parsed_result_planning = manager.parse_response(output_planning)
        info_pool.completed_plan = parsed_result_planning['completed_subgoal']
        info_pool.plan = parsed_result_planning['plan']
        if not raw_response:
            _record_step_timing()
            _finalize_task_result(hit_step_limit=1.0, status="failed_planning", error="Error calling vLLM in planning phase.")
            raise RuntimeError('Error calling vLLM in planning phase.')
        
        print('Completed subgoal: ' + info_pool.completed_plan)
        print('Planning thought: ' + parsed_result_planning['thought'])
        print('Plan: ' + info_pool.plan, "\n")

        manager_finished, finish_reason = _plan_marks_finished(info_pool.plan, info_pool.last_action)
        if finish_reason:
            print(f"[Info] {finish_reason}")
        if manager_finished:
            print("Instruction finished by manager plan, stop the process.")
            _record_step_timing()
            _finalize_task_result(hit_step_limit=0.0, status="finished_by_manager")
            break
        else:
            print("\n### Operator ... ###\n")

            prompt_action = executor.get_prompt(info_pool)
            llm_start = time.perf_counter()
            output_action, message_operator, raw_response = vllm.predict_mm(
                prompt_action,
                [local_image_dir],
            )
            _llm_timing("operator", llm_start, raw_response)
            
            if not raw_response:
                _record_step_timing()
                _finalize_task_result(hit_step_limit=1.0, status="failed_operator", error="Error calling LLM in operator phase.")
                raise RuntimeError('Error calling LLM in operator phase.')
            parsed_result_action = executor.parse_response(output_action)
            action_thought, action_object_str, action_description = parsed_result_action['thought'], parsed_result_action['action'], parsed_result_action['description']
            
            info_pool.last_action_thought = action_thought
            info_pool.last_summary = action_description
            
            if (not action_thought) or (not action_object_str):
                print('Action prompt output is not in the correct format.')
                info_pool.last_action = {"action": "invalid"}
                info_pool.action_history.append({"action": "invalid"})
                info_pool.summary_history.append(action_description)
                info_pool.action_outcomes.append("C")
                info_pool.error_descriptions.append("invalid action format, do nothing.")
                _record_step_timing()
                continue
        
        action_object_str = action_object_str.replace("```", "").replace("json", "").strip()
        print('Thought: ' + action_thought)
        print('Action: ' + action_object_str)
        print('Action description: ' + action_description)

        try:
            action_object = json.loads(action_object_str)
            operator_response = f'''### Thought ###
{action_thought}

### Action ###
{action_object}

### Description ###
{action_description}'''
            
            if action_object['action'] == "answer":
                message_file = os.path.join(message_save_path, "operator.json")
                _write_step_log(
                    log_file=message_file,
                    name="operator",
                    messages=message_operator,
                    response=operator_response,
                    step_id=step + 1,
                )

                answer_content = action_object['text']
                print(f"Instruction finished, answer: {answer_content}, stop the process.")
                _record_step_timing()
                _finalize_task_result(
                    hit_step_limit=0.0,
                    status="finished_with_answer",
                    answer=answer_content,
                )
                break
            
            if coor_type != "abs":
                if "coordinate" in action_object:
                    action_object['coordinate'] = [int(action_object['coordinate'][0] / 1000 * width), int(action_object['coordinate'][1] / 1000 * height)]
                if "coordinate2" in action_object:
                    action_object['coordinate2'] = [int(action_object['coordinate2'][0] / 1000 * width), int(action_object['coordinate2'][1] / 1000 * height)]
            
            if action_object['action'] == "click":
                controller.tap(action_object['coordinate'][0], action_object['coordinate'][1])
            elif action_object['action'] == "swipe":
                controller.slide(action_object['coordinate'][0], action_object['coordinate'][1], action_object['coordinate2'][0], action_object['coordinate2'][1])
            elif action_object['action'] == "type":
                controller.type(action_object['text'])
            elif action_object['action'] == "system_button":
                if action_object['button'] == "Back":
                    controller.back()
                elif action_object['button'] == "Home":
                    controller.home()
            
        except:
            info_pool.last_action = {"action": "invalid"}
            info_pool.action_history.append({"action": "invalid"})
            info_pool.summary_history.append(action_description)
            info_pool.action_outcomes.append("C")
            info_pool.error_descriptions.append("invalid action format, do nothing.")
            local_image_dir2 = local_image_dir
            _record_step_timing()
            continue
        
        message_file = os.path.join(message_save_path, "operator.json")
        _write_step_log(
            log_file=message_file,
            name="operator",
            messages=message_operator,
            response=operator_response,
            step_id=step + 1,
        )

        info_pool.last_action = json.loads(action_object_str)
        
        if step == 0:
            time.sleep(8) # maybe a pop-up when first open an app
        time.sleep(2)
        
        current_time = datetime.now()
        formatted_time = current_time.strftime(f'%Y-%m-%d-{current_time.hour * 3600 + current_time.minute * 60 + current_time.second}-{str(uuid.uuid4().hex[:8])}')
        local_image_dir2 = os.path.join(image_save_path, f"screenshot_{formatted_time}.png")
        
        if not _capture_screenshot_with_retry(controller, local_image_dir2):
            _record_step_timing()
            _finalize_task_result(
                hit_step_limit=1.0,
                status="failed_screenshot",
                error=f"Failed to capture screenshot after retries: {local_image_dir2}",
            )
            raise RuntimeError(f"Failed to capture screenshot after retries: {local_image_dir2}")
        
        print("\n### Action Reflector ... ###\n")
        prompt_action_reflect = action_reflector.get_prompt(info_pool)
        llm_start = time.perf_counter()
        output_action_reflect, message_reflector, raw_response = vllm.predict_mm(
            prompt_action_reflect,
            [
                local_image_dir,
                local_image_dir2,
            ],
        )
        _llm_timing("reflector", llm_start, raw_response)
        
        message_file = os.path.join(message_save_path, "reflector.json")
        _write_step_log(
            log_file=message_file,
            name="reflector",
            messages=message_reflector,
            response=output_action_reflect,
            step_id=step + 1,
        )
        
        parsed_result_action_reflect = action_reflector.parse_response(output_action_reflect)
        outcome, error_description = (
            parsed_result_action_reflect['outcome'], 
            parsed_result_action_reflect['error_description']
        )
        progress_status = info_pool.completed_plan
        
        if "A" in outcome: # Successful. The result of the last action meets the expectation.
          action_outcome = "A"
        elif "B" in outcome: # Failed. The last action results in a wrong page. I need to return to the previous state.
            action_outcome = "B"
        elif "C" in outcome: # Failed. The last action produces no changes.
            action_outcome = "C"
        else:
            _record_step_timing()
            _finalize_task_result(hit_step_limit=1.0, status="failed_reflector", error=f"Invalid outcome: {outcome}")
            raise ValueError("Invalid outcome:", outcome)
        
        print('Action reflection outcome: ' + action_outcome)
        print('Action reflection error description: ' + error_description)
        print('Action reflection progress status: ' + progress_status, "\n")
        
        info_pool.action_history.append(json.loads(action_object_str))
        info_pool.summary_history.append(action_description)
        info_pool.action_outcomes.append(action_outcome)
        info_pool.error_descriptions.append(error_description)
        info_pool.progress_status = progress_status
        
        if action_outcome == "A" and if_notetaker:
            print("\n### NoteKeeper ... ###\n")
            prompt_note = notetaker.get_prompt(info_pool)
            llm_start = time.perf_counter()
            output_note, message_notekeeper, raw_response = vllm.predict_mm(
                prompt_note,
                [local_image_dir2],
            )
            _llm_timing("notekeeper", llm_start, raw_response)
            
            message_file = os.path.join(message_save_path, "notekeeper.json")
            _write_step_log(
                log_file=message_file,
                name="notekeeper",
                messages=message_notekeeper,
                response=output_note,
                step_id=step + 1,
            )
            
            parsed_result_note = notetaker.parse_response(output_note)
            important_notes = parsed_result_note['important_notes']
            info_pool.important_notes = important_notes

            print('Important notes: ' + important_notes, "\n")

        _record_step_timing()

        if single_step_only:
            print("single_step_only enabled: finished step 1 and exiting.")
            _finalize_task_result(hit_step_limit=0.0, status="single_step_only")
            break

    if not os.path.exists(task_result_path):
        _finalize_task_result(hit_step_limit=1.0, status="max_step_limit")

if __name__ == '__main__':
    parser = argparse.ArgumentParser(
        description="Run Mobile-Agent-v3 with a given model and instruction"
    )
    parser.add_argument("--adb_path", type=str)
    parser.add_argument("--hdc_path", type=str)   
    parser.add_argument("--api_key", type=str)
    parser.add_argument("--base_url", type=str)
    parser.add_argument("--model", type=str)
    parser.add_argument("--instruction", type=str)
    parser.add_argument("--add_info", type=str, default="")
    parser.add_argument("--coor_type", type=str, default="abs")
    parser.add_argument("--notetaker", type=_parse_bool_flag, nargs='?', const=True, default=False)
    parser.add_argument("--single_step_only", action="store_true")
    args = parser.parse_args()
    
    run_instruction(
        args.adb_path,
        args.hdc_path,
        args.api_key,
        args.base_url,
        args.model,
        args.instruction,
        args.add_info,
        args.coor_type,
        args.notetaker,
        single_step_only=args.single_step_only,
    )
