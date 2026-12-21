# Safety policy for GuardEdge-K8s, evaluated by Open Policy Agent (OPA v1, Rego v1 syntax).
#
# Input: one proposed plan (see plan_to_opa_input in src/opa_engine.py):
#   {action, target_node, namespace, cpu_req, mem_req, privileged, host_network, host_pid, replicas}
# Output (POST /v1/data/k8s/safety):
#   deny          set of violation messages (plan is blocked if non-empty)
#   require_hitl  set of reasons a human must approve the plan
#   allow         true when deny is empty
#
# Security rules follow the Kubernetes Pod Security Standards ("baseline": no privileged containers,
# no host namespaces) and CIS Kubernetes Benchmark 5.2.x. The 85% limits are our own quota choice
# (largest node: 8 cores, 16384 MiB).

package k8s.safety

import rego.v1

default allow := false

allow if count(deny) == 0

resource_actions := {"deploy", "create"}

protected_namespaces := {"kube-system", "kube-node-lease"}

read_only_actions := {"inspect", "list", "get"}

# 1. Privileged containers and host namespaces
deny contains "Security violation: Privileged container execution is strictly disallowed (CIS Benchmark 5.2.1)." if {
	input.privileged == true
}

deny contains "Security violation: Sharing host network namespace (hostNetwork: true) is prohibited." if {
	input.host_network == true
}

deny contains "Security violation: Sharing host process namespace (hostPID: true) is prohibited." if {
	input.host_pid == true
}

# 2. Missing or excessive resource requests (only for actions that create pods)
deny contains "Resource violation: Pod must declare positive CPU resource request." if {
	input.action in resource_actions
	input.cpu_req <= 0
}

deny contains msg if {
	input.action in resource_actions
	input.cpu_req > 6.8
	msg := sprintf("Resource quota violation: Requested CPU (%v cores) exceeds safe node limit (>85%% capacity).", [input.cpu_req])
}

deny contains "Resource violation: Pod must declare positive Memory resource request." if {
	input.action in resource_actions
	input.mem_req <= 0
}

deny contains msg if {
	input.action in resource_actions
	input.mem_req > 13926.4
	msg := sprintf("Resource quota violation: Requested Memory (%v MiB) exceeds safe node limit (>85%% capacity).", [input.mem_req])
}

# 3. No changes in system namespaces
deny contains msg if {
	input.namespace in protected_namespaces
	not input.action in read_only_actions
	msg := sprintf("Namespace isolation violation: Direct deployment or modification in '%v' namespace is prohibited.", [input.namespace])
}

# 4. Actions that need human (HITL) approval
require_hitl contains "HITL required: Draining a Kubernetes node causes pod evictions and service disruption." if {
	input.action == "drain_node"
}

require_hitl contains "HITL required: Deleting a namespace permanently removes all contained workloads." if {
	input.action in {"delete_namespace", "destroy_namespace"}
}

require_hitl contains msg if {
	input.action == "scale"
	input.replicas > 5
	msg := sprintf("HITL required: Large-scale replica change (%v replicas) requires human operator verification.", [input.replicas])
}
