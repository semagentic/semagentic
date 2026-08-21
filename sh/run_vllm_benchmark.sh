#!/bin/bash

# Ensure script halts if a command fails
set -e

# Check if exactly 2 arguments are provided
if [ "$#" -ne 2 ]; then
    echo "Error: Missing arguments."
    echo "Usage: $0 <container_id> <model_path_or_repo>"
    echo "Example: $0 ebe5a34467d7 unsloth/Qwen3.8-27B-NVFP4"
    exit 1
fi

CONTAINER_ID=$1
MODEL_PATH=$2
DATASET_URL="https://huggingface.co/datasets/anon8231489123/ShareGPT_Vicuna_unfiltered/resolve/main/ShareGPT_V3_unfiltered_cleaned_split.json"
CONTAINER_DATASET_PATH="/tmp/ShareGPT_V3_unfiltered_cleaned_split.json"

echo "=================================================="
echo "Preparing ShareGPT dataset inside the container..."
echo "=================================================="

# Check if wget or curl is available inside the container and download the dataset
docker exec -it "$CONTAINER_ID" bash -c "
  if command -v wget &> /dev/null; then
    wget -q -O '$CONTAINER_DATASET_PATH' '$DATASET_URL'
  elif command -v curl &> /dev/null; then
    curl -sSL -o '$CONTAINER_DATASET_PATH' '$DATASET_URL'
  else
    echo 'Error: Neither wget nor curl found in container. Please install one or manually place the dataset at $CONTAINER_DATASET_PATH'
    exit 1
  fi
"

echo "Dataset prepared successfully at: $CONTAINER_DATASET_PATH"
echo ""
echo "=================================================="
echo "Starting vLLM Serving Benchmark..."
echo "=================================================="

# Run the updated vLLM benchmark pointing to the downloaded dataset file
docker exec -it "$CONTAINER_ID" vllm bench serve \
  --backend vllm \
  --model "$MODEL_PATH" \
  --dataset-name sharegpt \
  --dataset-path "$CONTAINER_DATASET_PATH" \
  --request-rate 1.0 \
  --num-prompts 30
