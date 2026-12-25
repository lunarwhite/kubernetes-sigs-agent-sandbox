# Gateway API Support for KinD Clusters

This directory contains resources to enable Kubernetes Gateway API support within KinD (Kubernetes in Docker) clusters. Since KinD doesn't have a native load balancer, we use `cloud-provider-kind` to provision an IP address for the Gateway resource. This enables the agentic-sandbox-client to connect to sandboxes in the cluster via a Kubernetes Gateway.

### Step-by-step Guide for Local Kind Cluster

This guide explains how to manually set up the Sandbox Router and Gateway API on a local KinD cluster.

1.  **Setup Agentic Sandbox and Python SDK Client:**
    a.  **Deploy Kind Cluster and Build Images:**
        From the repository root, create the kind cluster, export `IMAGE_TAG`, and load the router and Python runtime images, which `make deploy-kind` doesn't build:
        ```bash
        make build
        make deploy-kind EXTENSIONS=true 
        export IMAGE_TAG=$(python3 -c "import sys; sys.path.append('dev/tools/shared'); from utils import get_image_tag; print(get_image_tag())")
        dev/tools/push-images --image-prefix=kind.local/ --kind-cluster-name=agent-sandbox --image-tag="$IMAGE_TAG" --images sandbox-router python-runtime-sandbox
        ```

    b.  **Deploy Sandbox Router:**
        Deploy the router with the image tag from step 1.a into `agent-sandbox-system`, the only namespace the sandboxes' default NetworkPolicy admits the router from. The router starts without `ROUTER_AUTH_TOKEN` only when `ALLOW_UNAUTHENTICATED_ROUTER=true`, which the last command sets. Use it only on a local cluster. Run the following commands:
        ```bash
        # From the root of the repository
        # Ensure IMAGE_TAG is set (see step 1.a)
        cd clients/python/agentic-sandbox-client/sandbox-router
        export SANDBOX_ROUTER_IMG=kind.local/sandbox-router:$IMAGE_TAG
        sed "s|\${ROUTER_IMAGE}|${SANDBOX_ROUTER_IMG}|g" sandbox_router.yaml | kubectl apply -n agent-sandbox-system -f -
        cd -
        kubectl set env -n agent-sandbox-system deployment/sandbox-router-deployment ALLOW_UNAUTHENTICATED_ROUTER=true
        ```

    c.  **Deploy Python Sandbox Template:**
        Deploy python runtime image manually using the correct image tag. Run the following commands:
        ```bash
        # From the root of the repository
        # Ensure IMAGE_TAG is set (see step 1.a)
        cd clients/python/agentic-sandbox-client/gateway-kind
        export PYTHON_SANDBOX_IMG=kind.local/python-runtime-sandbox:$IMAGE_TAG
        sed "s|IMAGE_PLACEHOLDER|${PYTHON_SANDBOX_IMG}|g" python-sandbox-template.yaml | kubectl apply -f -
        cd -
        ```
    
    d.  **Install SDK:** Follow the SDK installation instructions in the [main client README](../README.md).

2.  **Install and Run cloud-provider-kind:**
    This component provides a load balancer implementation for KinD.

    Run the following commands from the root of the repository to install and run `cloud-provider-kind` in the background, enabling the Gateway API controller:
    ```bash
    make deploy-cloud-provider-kind
    ```
    
    *See [cloud-provider-kind documentation](https://github.com/kubernetes-sigs/cloud-provider-kind) for more details.*

3.  **Deploy KinD Gateway Resources:**
    Apply the Gateway, and HTTPRoute from this directory into the router's namespace:
    ```bash
    cd clients/python/agentic-sandbox-client/gateway-kind
    kubectl apply -n agent-sandbox-system -f gateway-kind.yaml
    ```
    
4.  **Test the Setup:**
    a.  **Check Gateway Status:** After a short time, verify that the Gateway has been assigned an IP address by `cloud-provider-kind`:
    ```bash  
    kubectl get gateway -n agent-sandbox-system
    ```
    You should see output similar to this, with an ADDRESS populated:
    ```bash
    NAME           CLASS                 ADDRESS       PROGRAMMED   AGE
    kind-gateway   cloud-provider-kind   192.168.8.3   True         2m
    ```
    If the ADDRESS is empty, wait a bit longer or check the `cloud-provider-kind` logs.
    
    b.  **Create a Sandbox in Gateway mode:** Create a `SandboxWarmPool` for the template from step 1.c, then use the SDK through the Gateway:
    ```bash
    kubectl apply -f - <<EOF
    apiVersion: extensions.agents.x-k8s.io/v1beta1
    kind: SandboxWarmPool
    metadata:
      name: python-sandbox-pool
      namespace: default
    spec:
      replicas: 1
      sandboxTemplateRef:
        name: python-sandbox-template
    EOF

    python - <<'EOF'
    from k8s_agent_sandbox import SandboxClient
    from k8s_agent_sandbox.models import SandboxGatewayConnectionConfig

    config = SandboxGatewayConnectionConfig(gateway_name="kind-gateway", gateway_namespace="agent-sandbox-system")
    with SandboxClient(connection_config=config) as client:
        sandbox = client.create_sandbox(warmpool="python-sandbox-pool", namespace="default")
        print(sandbox.commands.run("echo 'Hello from the sandbox!'").stdout)
    EOF
    ```

5. **Clean up:** To stop the cloud-provider-kind process, run:
    ```bash
    # From the root of the repository
    make kill-cloud-provider-kind
    ```
