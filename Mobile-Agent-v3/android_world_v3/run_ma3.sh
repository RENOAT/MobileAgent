# # 只保留 ERROR（默认其实也是 ERROR，但有些版本/依赖会更吵）
# export GRPC_VERBOSITY=ERROR
# # 禁止 trace（避免更吵）
# unset GRPC_TRACE
# # 避免 gRPC DNS 解析日志刷屏（部分环境会触发 Message too long）
# export GRPC_DNS_RESOLVER=native


current_time=$(date +"%Y-%m-%d_%H-%M-%S")
LOG="log_ma3_"$current_time".log"

MODEL_NAME="mobile_agent_v3"
MODEL="/diskpool/home/yangql/models/GUI-Owl-7B/output/gui-owl-test-fullft/awq_w4a16" 
API_KEY="dummy"
BASE_URL="http://localhost:22222/v1"
TRAJ_OUTPUT_PATH="traj_"$current_time

if command -v stdbuf >/dev/null 2>&1; then
  PYTHONUNBUFFERED=1 python run_ma3.py \
    --suite_family=android_world \
    --agent_name=$MODEL_NAME \
    --model=$MODEL \
    --api_key=$API_KEY \
    --base_url=$BASE_URL \
    --traj_output_path=$TRAJ_OUTPUT_PATH \
    --grpc_port=8554 \
    --console_port=5554 2>&1 \
    | stdbuf -oL -eL grep -v "fork_posix.cc:71" \
    | stdbuf -oL -eL grep -v "recvmsg encountered uncommon error: Message too long" \
    | stdbuf -oL -eL tee "$LOG"
else
  PYTHONUNBUFFERED=1 python run_ma3.py \
    --suite_family=android_world \
    --agent_name=$MODEL_NAME \
    --model=$MODEL \
    --api_key=$API_KEY \
    --base_url=$BASE_URL \
    --traj_output_path=$TRAJ_OUTPUT_PATH \
    --grpc_port=8554 \
    --console_port=5554 2>&1 \
    | grep -v "fork_posix.cc:71" \
    | grep -v "recvmsg encountered uncommon error: Message too long" \
    | awk '{print; fflush()}' \
    | tee "$LOG"
fi
