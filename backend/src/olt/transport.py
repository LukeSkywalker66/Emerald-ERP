"""Transporte CLI para OLTs (SSH / Telnet) con manejo de prompt y paging.

OOP: `BaseTransport` define el contrato; `SshTransport` y `TelnetTransport` son
las implementaciones. Usan `pexpect` porque el CLI de las OLTs no es un shell:
necesita esperar prompt y resolver paging (`---- More ----`).

El `throttle` (`command_delay`) permite espaciar comandos para no saturar la OLT.
"""
import time
from abc import ABC, abstractmethod
from typing import Optional

import pexpect

from src import config


class BaseTransport(ABC):
    """Contrato de transporte CLI interactivo."""

    PROMPT = (
        r"(?:^|\r\n|\n|\r)(?:"
        r"[A-Za-z0-9_.-]+(?:\([A-Za-z0-9_.-]*\))?[>#]"  # ZXAN(config)#, VD2(config)#, ZXAN#, Switch#
        r"|<[A-Za-z0-9_.-]+>"          # Huawei classic user view: <Huawei>
        r"|\[~?[A-Za-z0-9_.-]+\]"     # Huawei classic system view: [Huawei] / [~Huawei]
        r")\s*$"
    )
    PAGING = r"---- More|--More--|Press any key to continue|Press to continue|Press 'Q'|Press Q|to break"
    LOGIN_USER = r"(?i)(username|login|user name|user)\s*:"
    LOGIN_PASS = r"(?i)password\s*:"

    def __init__(
        self,
        host: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        port: int = 22,
        timeout: int = 30,
        command_delay: float = 0.5,
        command_terminator: str = "\n",
        login_terminator: str = "\n",
    ):
        self.host = host
        self.username = username
        self.password = password
        self.port = port
        self.timeout = timeout
        self.command_delay = command_delay
        self.command_terminator = command_terminator
        self.login_terminator = login_terminator
        self._session: Optional[pexpect.spawn] = None

    @property
    def connected(self) -> bool:
        return self._session is not None and self._session.isalive()

    @abstractmethod
    def _spawn(self) -> pexpect.spawn:
        """Crea el proceso subyacente (`ssh` o `telnet`)."""

    def connect(self) -> bool:
        """Conecta y autentica. Devuelve True si quedó en prompt."""
        if self.connected:
            return True
        try:
            self._session = self._spawn()
            idx = self._session.expect(
                [self.LOGIN_USER, self.LOGIN_PASS, self.PROMPT], timeout=self.timeout
            )
            if idx == 0:  # pidió usuario (telnet)
                self._session.send((self.username or "") + self.login_terminator)
                idx = self._session.expect([self.LOGIN_PASS, self.PROMPT], timeout=self.timeout)
                if idx == 0:  # pidió password tras usuario
                    self._session.send((self.password or "") + self.login_terminator)
                    self._session.expect(self.PROMPT, timeout=self.timeout)
            elif idx == 1:  # pidió password directo (SSH con password auth)
                self._session.send((self.password or "") + self.login_terminator)
                self._session.expect(self.PROMPT, timeout=self.timeout)

            # Settle: algunos firmwares (Huawei) emiten un banner/motd retardado
            # tras el primer prompt ("initial password", etc.). Si no se consume,
            # ensucia el primer comando. Se espera a que llegue y se drena.
            try:
                time.sleep(2)
                self._session.read_nonblocking(size=65535, timeout=1)
            except Exception:
                pass
            # Flush: una línea vacía + prompt asegura que el line editor quedó
            # limpio (evita que el 1er comando real pierda su primer carácter
            # mientras el equipo aún drenaba banner/eco retardado).
            try:
                self._session.send(self.command_terminator)
                self._session.expect(self.PROMPT, timeout=self.timeout)
            except Exception:
                pass
            return True
        except Exception as exc:
            self.close()
            config.logger.warning("[OLT] transporte connect falló %s: %s", self.host, exc)
            return False

    def send_command(self, command: str, timeout: Optional[int] = None) -> str:
        """Envía un comando y devuelve la salida, resolviendo paging."""
        if not self.connected:
            if not self.connect():
                return ""
        timeout = timeout or self.timeout
        try:
            self._session.send(command + self.command_terminator)
            output = ""
            pages = 0
            while True:
                idx = self._session.expect(
                    [self.PROMPT, self.PAGING, pexpect.TIMEOUT, pexpect.EOF], timeout=timeout
                )
                output += self._session.before or ""
                if idx == 1:  # paging → espacio para continuar
                    # Tope anti-bucle: si el firmware pide "More" sin avanzar (o la
                    # salida es gigante), cortamos en vez de colgar el job indefinidamente.
                    if pages >= 2000:
                        break
                    pages += 1
                    self._session.send(" ")
                    continue
                break
        except Exception as exc:
            config.logger.warning("[OLT] send_command falló en %s: %s", self.host, exc)
        if self.command_delay:
            time.sleep(self.command_delay)
        return output.strip()

    def settle(self, seconds: float = 1.0) -> None:
        """Drena eco/banner retardado (Huawei MA5800) antes del siguiente comando.

        Algunos firmwares emiten el prompt/eco del comando anterior con retardo;
        si no se drena, el `expect` del comando siguiente matchea un prompt viejo
        y devuelve salida desfasada (un comando de atraso)."""
        try:
            time.sleep(seconds)
            if self._session is not None:
                self._session.read_nonblocking(size=65535, timeout=1)
        except Exception:
            pass

    def close(self):
        if self._session is not None:
            try:
                self._session.close(force=True)
            except Exception:
                pass
            self._session = None


class SshTransport(BaseTransport):
    """SSH con algoritmos legacy para OLTs viejas (MA5608T/MA5800)."""

    def _spawn(self) -> pexpect.spawn:
        args = [
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "Ciphers=+aes128-cbc,aes192-cbc,aes256-cbc",
            "-o", "MACs=+hmac-sha1",
            "-o", "KexAlgorithms=+diffie-hellman-group1-sha1",
            "-o", "HostKeyAlgorithms=+ssh-rsa,ssh-dss",
            "-o", "PubkeyAcceptedKeyTypes=+ssh-rsa,ssh-dss",
            "-p", str(self.port),
        ]
        target = f"{self.username}@{self.host}" if self.username else self.host
        args.append(target)
        return pexpect.spawn("ssh", args, timeout=self.timeout, encoding="utf-8")


class TelnetTransport(BaseTransport):
    """Telnet (último recurso; credenciales en claro, solo red de gestión)."""

    def _spawn(self) -> pexpect.spawn:
        return pexpect.spawn(
            "telnet", [self.host, str(self.port)], timeout=self.timeout, encoding="utf-8"
        )
