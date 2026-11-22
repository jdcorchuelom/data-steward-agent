"""Prueba de carga con Locust contra agent_api (usar LLM_MODE=fake para no gastar tokens).

  locust -f loadtest/locustfile.py --headless -u 20 -r 5 -t 60s --host http://localhost:8080 --csv reports/load
  python loadtest/check_slo.py --csv reports/load_stats.csv
"""

import json
import os
import random
import time

from locust import HttpUser, between, task

TOKEN = os.getenv("AGENT_API_TOKEN", "")
PERSONAS = ["valeria", "andres", "sofia", "lucia", "carlos"]
MENSAJES = [
    "¿Dónde está la tasa de mora mensual de Panamá?",
    "Verifica mi acceso a silver_credito.cuentas_tarjeta.",
    "Necesito los datos de clientes.",
    "¿Qué datos de ventas hay para Perú?",
    "Explícame la regla R04.",
]


class StewardUser(HttpUser):
    wait_time = between(0.5, 2)

    def on_start(self):
        self.persona = random.choice(PERSONAS)
        self.session = f"load-{self.persona}-{random.randint(0, 10**9)}"
        self.headers = {"X-Steward-User": self.persona}
        if TOKEN:
            self.headers["X-Service-Token"] = TOKEN

    @task(5)
    def chat(self):
        body = {"session_id": self.session, "usuario": self.persona, "mensaje": random.choice(MENSAJES)}
        t0 = time.perf_counter()
        with self.client.post("/v1/chat", json=body, headers=self.headers, stream=True,
                              catch_response=True, name="/v1/chat (stream completo)") as r:
            if r.status_code != 200:
                r.failure(f"HTTP {r.status_code}")
                return
            done = False
            for line in r.iter_lines():
                if line and line.startswith(b"data:"):
                    try:
                        if json.loads(line[5:]).get("type") == "done":
                            done = True
                    except ValueError:
                        pass
            if done:
                r.success()
                # Locust mide hasta recibir cabeceras; registramos el tiempo total del stream aparte.
                self.environment.events.request.fire(
                    request_type="SSE", name="/v1/chat (total hasta done)",
                    response_time=(time.perf_counter() - t0) * 1000, response_length=0, exception=None,
                    context={})
            else:
                r.failure("stream sin evento done")

    @task(1)
    def health(self):
        self.client.get("/healthz")
