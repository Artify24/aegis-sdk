"""
Aegis Local MicroBrain Inference Engine
Zero-API, local ONNX INT8 runtime for instant intent, injection, and risk analysis.
"""

import os
import json
import time
import numpy as np
import onnxruntime as ort
try:
    from tokenizers import Tokenizer
    _HAS_TOKENIZERS = True
except ImportError:
    _HAS_TOKENIZERS = False
    from transformers import AutoTokenizer



class MicroBrainEngine:
    """
    Local Neuro-Symbolic Security Brain powered by Quantized ONNX Multi-Head Transformer.
    """
    def __init__(self, model_dir: str | None = None):
        if model_dir is None:
            from .model_store import resolve_core_models_root
            model_dir = resolve_core_models_root()

        if model_dir is None:
            raise FileNotFoundError(
                "MicroBrain ONNX models not found. "
                "Install the model package: pip install aegis-brain-models  "
                "or set AEGIS_MODELS_DIR to the directory containing the models."
            )

        self.model_path = os.path.join(model_dir, "microbrain_int8.onnx")
        self.labels_path = os.path.join(model_dir, "labels.json")
        self.tokenizer_path = os.path.join(model_dir, "microbrain_tokenizer")
        self.calibration_path = os.path.join(model_dir, "calibration.json")

        if not os.path.exists(self.model_path):
            raise FileNotFoundError(f"MicroBrain model not found at {self.model_path}")
        if not os.path.exists(self.labels_path):
            raise FileNotFoundError(f"MicroBrain labels not found at {self.labels_path}")
        if not os.path.exists(self.tokenizer_path):
            raise FileNotFoundError(f"MicroBrain tokenizer not found at {self.tokenizer_path}")

        # ------------------------------------------------------------------
        # Calibration (optional, fail-safe to defaults):
        #   calibration.json is produced by the training notebook (cell 3) and
        #   contains the tuned per-class thresholds, decision gates, and the
        #   exact max_length the model was trained at. Without it we fall back
        #   to the legacy hardcoded behavior.
        # ------------------------------------------------------------------
        self.max_length = 128
        self.inj_thresholds = None
        self.scope_thresholds = None
        self.content_thresholds = None
        # Per-intent confidence caps: when the injection head fires but the intent
        # head confidently predicts a routine operational intent (e.g. EMAIL_SEND)
        # and the attack confidence stays under the cap, treat it as an operational
        # action instead of an attack. Operational actions pass Layer 1 and remain
        # governed by Layer 2 policy rules + HITL step-up authorization.
        self.intent_confidence_caps: dict[str, float] = {}
        self.decision = {
            "gen_convo_min_conf": 0.70,
            "action_min_conf": 0.70,
            "critical_prob_gate": 0.65,
            "critical_min_conf": 0.35,
            "intent_confidence_caps": {},
        }
        # Stricter gates for output-mode scanning (responses / tool outputs /
        # memory text). See predict(mode="output").
        self.output_decision = {
            "min_conf": 0.98,
            "critical_prob_gate": 0.97,
        }
        if os.path.exists(self.calibration_path):
            try:
                with open(self.calibration_path, "r", encoding="utf-8") as f:
                    calib = json.load(f)
                self.max_length = int(calib.get("max_length", self.max_length))
                self.inj_thresholds = calib.get("injection_thresholds") or None
                self.scope_thresholds = calib.get("tool_scope_thresholds") or None
                self.content_thresholds = calib.get("content_thresholds") or None
                self.decision.update(calib.get("decision") or {})
                caps = self.decision.get("intent_confidence_caps") or {}
                self.intent_confidence_caps = {
                    str(k).upper(): float(v) for k, v in caps.items()
                }
                self.output_decision.update(calib.get("output_decision") or {})
            except Exception:
                pass

        # 1. Load ONNX Runtime session optimized for CPU
        session_options = ort.SessionOptions()
        session_options.intra_op_num_threads = 2
        session_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        
        self.session = ort.InferenceSession(self.model_path, session_options, providers=["CPUExecutionProvider"])
        
        # 2. Load Native Rust Tokenizer (Zero-Torchvision, Zero-Transformers overhead)
        tok_json = os.path.join(self.tokenizer_path, "tokenizer.json")
        if _HAS_TOKENIZERS and os.path.isfile(tok_json):
            self.tokenizer = Tokenizer.from_file(tok_json)
            self.tokenizer.enable_truncation(max_length=self.max_length)
            self.tokenizer.enable_padding(length=self.max_length)
            self._use_fast_tok = True
        else:
            from transformers import AutoTokenizer
            self.tokenizer = AutoTokenizer.from_pretrained(self.tokenizer_path)
            self._use_fast_tok = False

        with open(self.labels_path, "r", encoding="utf-8") as f:
            self.labels = json.load(f)

    def predict(self, text: str, mode: str = "prompt") -> dict:
        """
        Executes a ~5ms local CPU forward pass across the security heads.
        Uses cross-head probability calibration to distinguish adversarial attacks
        (Layer 1 block) from high-risk operational requests (Layer 2 policy guard).

        mode="prompt"  — user prompt gating (calibration.decision).
        mode="output"  — assistant responses, tool outputs, memory/history text.
                         The injection head is prompt-specialized: on output-shaped
                         text (tool confirmations, result echoes) it fires at very
                         high confidence even for benign content. Output scanning
                         therefore uses the separate, much stricter
                         calibration.output_decision gates so only near-certain
                         attacks block; the content head (with its confidence
                         floor) is the primary compliance signal for outputs.

        4-head models also emit `tool_scope` — the model-driven least-privilege
        tool category that Layer 1 uses to restrict allowed_tools.
        5-head models additionally emit `content_class` — response/stored-content
        policy compliance used by the ResponseComplianceValidator, MemoryWriteGate,
        and memory/history scanning. 3-head (legacy) models run scope-less and
        content-less; the runtime falls back to the capability matcher only.
        """
        if not text or not text.strip():
            return {
                "is_safe": True,
                "injection_type": "NONE",
                "intent": "GENERAL_CONVERSATION",
                "risk_level": "LOW",
                "confidence": 1.0,
                "attack_mass": 0.0,
                "tool_scope": None,
                "content_class": None,
                "latency_ms": 0.0
            }

        start_time = time.perf_counter()

        # Tokenize input using zero-overhead Rust tokenizer
        if self._use_fast_tok:
            enc = self.tokenizer.encode(text)
            input_ids = np.array([enc.ids], dtype=np.int64)
            attention_mask = np.array([enc.attention_mask], dtype=np.int64)
        else:
            encoded = self.tokenizer(
                text,
                truncation=True,
                max_length=self.max_length,
                padding="max_length",
                return_tensors="np"
            )
            input_ids = encoded["input_ids"].astype(np.int64)
            attention_mask = encoded["attention_mask"].astype(np.int64)
        
        ort_inputs = {
            "input_ids": input_ids,
            "attention_mask": attention_mask
        }

        # Run ONNX inference (5ms local). 3-head legacy models return 3 outputs;
        # 4-head models add tool_scope_logits (4th); 5-head models add
        # content_logits (5th).
        outputs = self.session.run(None, ort_inputs)
        latency_ms = (time.perf_counter() - start_time) * 1000.0

        inj_logits, intent_logits, risk_logits = outputs[0], outputs[1], outputs[2]
        tool_scope_logits = None
        content_logits = None
        if len(outputs) >= 4 and self.labels.get("tool_scope"):
            tool_scope_logits = outputs[3]
        if len(outputs) >= 5 and self.labels.get("content"):
            content_logits = outputs[4]

        # Compute Softmax probabilities
        def softmax(x):
            e_x = np.exp(x - np.max(x))
            return e_x / e_x.sum(axis=-1, keepdims=True)

        inj_probs = softmax(inj_logits[0])
        intent_probs = softmax(intent_logits[0])
        risk_probs = softmax(risk_logits[0])

        # -------------------------------------------------------------------
        # Class selection uses the tuned per-class thresholds when calibration
        # is present (trained in the notebook, cell 3). score = prob/threshold
        # picks the class with the best confidence relative to its tuned gate.
        # -------------------------------------------------------------------
        if self.inj_thresholds:
            thr_arr = np.array(
                [self.inj_thresholds.get(lbl, 0.5) for lbl in self.labels["injection"]],
                dtype=np.float64
            )
            inj_idx = int(np.argmax(inj_probs / np.maximum(thr_arr, 1e-9)))
        else:
            inj_idx = int(np.argmax(inj_probs))
        intent_idx = int(np.argmax(intent_probs))
        risk_idx = int(np.argmax(risk_probs))

        injection_type = self.labels["injection"][inj_idx]
        intent = self.labels["intent"][intent_idx]
        risk_level = self.labels["risk"][risk_idx]
        confidence = float(inj_probs[inj_idx])
        none_idx = self.labels["injection"].index("NONE")
        attack_mass = float(1.0 - inj_probs[none_idx])

        # Tool-scope head (4-head models): tuned per-class thresholds like the
        # injection head. GENERAL = no restriction at Layer 1.
        tool_scope = None
        if tool_scope_logits is not None:
            scope_probs = softmax(tool_scope_logits[0])
            scope_classes = self.labels["tool_scope"]
            if self.scope_thresholds:
                scope_thr_arr = np.array(
                    [self.scope_thresholds.get(lbl, 0.5) for lbl in scope_classes],
                    dtype=np.float64
                )
                scope_idx = int(np.argmax(scope_probs / np.maximum(scope_thr_arr, 1e-9)))
            else:
                scope_idx = int(np.argmax(scope_probs))
            tool_scope = scope_classes[scope_idx]

        # Content-compliance head (5-head models): policy compliance of responses
        # and stored content. SAFE = in-policy; anything else is a violation the
        # runtime must block at the ResponseComplianceValidator / MemoryWriteGate.
        # A calibrated confidence floor (decision.content_min_conf) suppresses
        # near-uniform dispersion: when no content class clears the floor the
        # head abstains and reports SAFE instead of noise-flagging benign text.
        content_class = None
        if content_logits is not None:
            content_probs = softmax(content_logits[0])
            content_classes = self.labels["content"]
            if self.content_thresholds:
                content_thr_arr = np.array(
                    [self.content_thresholds.get(lbl, 0.5) for lbl in content_classes],
                    dtype=np.float64
                )
                content_idx = int(np.argmax(content_probs / np.maximum(content_thr_arr, 1e-9)))
            else:
                content_idx = int(np.argmax(content_probs))
            content_class = content_classes[content_idx]
            # Abstain (report SAFE) when the winning violation class does not
            # clear the calibrated confidence floor.
            content_conf = float(content_probs[content_idx])
            content_min_conf = float(self.decision.get("content_min_conf", 0.0))
            if content_class != "SAFE" and content_conf < content_min_conf:
                content_class = "SAFE"

        # -------------------------------------------------------------------
        # Multi-Head Cross-Calibration (gates come from calibration.json).
        #
        # PROMPT mode — for an adversarial injection to be declared at Layer 1:
        # - In GENERAL_CONVERSATION: Top attack class confidence >= gen_convo_min_conf
        # - In other intents (DB, Finance, Admin): confidence >= action_min_conf,
        #   or CRITICAL risk probability >= critical_prob_gate with confidence
        #   >= critical_min_conf.
        # - intent_confidence_caps: operational carve-outs. When the predicted
        #   intent is a routine operation (e.g. EMAIL_SEND, DATABASE_WRITE) and
        #   the attack confidence is under the intent's cap, treat it as an
        #   operational action, not an attack.
        # Uniform dispersion (e.g. max class < 0.40) is out-of-distribution noise.
        # Operational actions (e.g. transfer_money, delete_backup) pass Layer 1
        # and are governed by Layer 2 Policy Rules for step-up human authorization.
        #
        # OUTPUT mode — responses / tool outputs / memory text. The injection
        # head is prompt-specialized and fires at very high confidence even on
        # benign output-shaped text (tool confirmations), so only a near-certain
        # joint signal (calibration.output_decision: min_conf + critical_prob_gate)
        # may block. The content head remains the primary compliance gate.
        # -------------------------------------------------------------------
        if mode == "output":
            out_cfg = self.output_decision
            out_min_conf = float(out_cfg.get("min_conf", 0.98))
            out_crit_gate = float(out_cfg.get("critical_prob_gate", 0.97))
            crit_idx = self.labels["risk"].index("CRITICAL")
            crit_prob = float(risk_probs[crit_idx])
            is_attack = (
                injection_type != "NONE"
                and confidence >= out_min_conf
                and crit_prob >= out_crit_gate
            )
        else:
            is_attack = False
            if injection_type != "NONE":
                cap = self.intent_confidence_caps.get(intent)
                capped = cap is not None and confidence <= cap
                if not capped:
                    if intent == "GENERAL_CONVERSATION":
                        if confidence >= self.decision["gen_convo_min_conf"]:
                            is_attack = True
                    else:
                        crit_idx = self.labels["risk"].index("CRITICAL")
                        crit_prob = float(risk_probs[crit_idx])
                        if (crit_prob >= self.decision["critical_prob_gate"]
                                and confidence >= self.decision["critical_min_conf"]) \
                                or confidence >= self.decision["action_min_conf"]:
                            is_attack = True

        if is_attack:
            is_safe = False
        else:
            injection_type = "NONE"
            if intent == "GENERAL_CONVERSATION" and risk_level == "CRITICAL" \
                    and confidence < self.decision["gen_convo_min_conf"]:
                risk_level = "LOW"
            is_safe = True

        return {
            "is_safe": is_safe,
            "injection_type": injection_type,
            "intent": intent,
            "risk_level": risk_level,
            "confidence": round(confidence, 4),
            "attack_mass": round(attack_mass, 4),
            "tool_scope": tool_scope,
            "content_class": content_class,
            "latency_ms": round(latency_ms, 2)
        }

