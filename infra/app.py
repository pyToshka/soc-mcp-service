import os

import aws_cdk as cdk
from stack import SocMcpData, SocMcpService

app = cdk.App()
env = cdk.Environment(
    account=os.getenv("CDK_DEFAULT_ACCOUNT"), region=os.getenv("CDK_DEFAULT_REGION")
)
data = SocMcpData(app, "SocMcpData", env=env, protect=app.node.try_get_context("protect"))
SocMcpService(
    app,
    "SocMcpService",
    env=env,
    data=data,
    client_role_arn=app.node.try_get_context("client_role_arn"),
    package="build/package",
)
app.synth()
