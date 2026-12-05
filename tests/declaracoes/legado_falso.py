"""Banco legado falso com o esquema real do apyb/associados.

Só as colunas que importam, mais as sensíveis (CPF, telefone, endereço, GitHub),
para provar que a exportação não as leva. Dados fictícios.
"""

import sqlite3

DDL = """
CREATE TABLE auth_user (
  id INTEGER PRIMARY KEY, username TEXT, email TEXT, first_name TEXT, last_name TEXT, password TEXT
);
CREATE TABLE members_category (id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE members_member (
  id INTEGER PRIMARY KEY, user_id INTEGER UNIQUE REFERENCES auth_user(id),
  category_id INTEGER REFERENCES members_category(id), cpf TEXT UNIQUE, github_user TEXT,
  phone TEXT, address TEXT, location TEXT
);
CREATE TABLE payment_paymenttype (id INTEGER PRIMARY KEY, category_id INTEGER, price NUMERIC, duration INTEGER);
CREATE TABLE payment_payment (
  id INTEGER PRIMARY KEY, member_id INTEGER, type_id INTEGER, date TEXT, code TEXT,
  valid_until TEXT, last_transaction_id INTEGER
);
CREATE TABLE payment_transaction (
  id INTEGER PRIMARY KEY, payment_id INTEGER, date TEXT, code TEXT, status TEXT, price NUMERIC
);
INSERT INTO members_category VALUES (1, 'Efetivo'), (2, 'Estudante');
INSERT INTO payment_paymenttype VALUES (1, 1, 40, 365), (2, 2, 20, 365);
"""


class LegadoFalso:
    def __init__(self, caminho):
        self.con = sqlite3.connect(caminho)
        self.con.executescript(DDL)
        self._ultimo = {"user": 0, "member": 0, "payment": 0, "transaction": 0}

    def _id(self, tabela):
        self._ultimo[tabela] += 1
        return self._ultimo[tabela]

    def membro(self, email, nome, sobrenome, categoria=1, cpf=None, pagamentos=(), uid=None):
        """pagamentos: [(data_do_pagamento, valido_ate, [(data_da_transacao, status), ...]), ...].

        A última transação de cada pagamento vira o last_transaction, como faz o signal do app.
        `uid` fixa o id da conta (auth_user.id); os outros ids seguem a ordem de inserção.
        """
        if uid is None:
            uid = self._id("user")
        else:
            self._ultimo["user"] = max(self._ultimo["user"], uid)
        self.con.execute(
            "INSERT INTO auth_user (id, username, email, first_name, last_name, password) VALUES (?,?,?,?,?,?)",
            (uid, f"u{uid}", email, nome, sobrenome, "!"),
        )
        mid = self._id("member")
        self.con.execute(
            "INSERT INTO members_member (id, user_id, category_id, cpf, github_user, phone, address, location)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (
                mid,
                uid,
                categoria,
                cpf or f"{mid:011d}",
                f"gh-secreto-{mid}",
                "+55 54 99999-0000",
                "Rua Secreta, 1",
                "Caxias do Sul",
            ),
        )
        for data_pagamento, valido_ate, transacoes in pagamentos:
            pid = self._id("payment")
            self.con.execute(
                "INSERT INTO payment_payment (id, member_id, type_id, date, code, valid_until) VALUES (?,?,?,?,?,?)",
                (pid, mid, categoria, data_pagamento, f"P{pid}", valido_ate),
            )
            ultima = None
            for data_transacao, status in transacoes:
                tid = self._id("transaction")
                self.con.execute(
                    "INSERT INTO payment_transaction (id, payment_id, date, code, status, price) VALUES (?,?,?,?,?,?)",
                    (tid, pid, data_transacao, f"T{tid}", status, 40),
                )
                ultima = tid
            self.con.execute("UPDATE payment_payment SET last_transaction_id = ? WHERE id = ?", (ultima, pid))
        self.con.commit()
        return mid
