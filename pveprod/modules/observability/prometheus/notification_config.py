"""Shared self-heal route used by the chart renderer and isolated notification tests."""


def self_heal_route():
    return {
        "receiver": "self-heal",
        "matchers": ['alertname=~"EvictedPodAccumulation|NodeDiskAlmostFull|RabbitMQDLQBacklog"'],
        "group_by": ["cluster", "env", "alertname", "namespace", "node", "mountpoint", "vhost", "queue", "pod"],
        "continue": True,
        "group_wait": "20s",
        "group_interval": "1m",
        "repeat_interval": "15m",
    }
