"""Synthetic single-capacity resource; packaged only by the CAP10 integration test."""
from contextlib import closing
import sqlite3
from uuid import uuid4

from packages.application_sdk import ApplicationMigration


def migrate(db):
    db.execute("""CREATE TABLE claims(number INTEGER PRIMARY KEY, actor TEXT, request TEXT,
        slot TEXT, day TEXT, active INTEGER DEFAULT 1, UNIQUE(actor,request))""")
    db.execute('CREATE UNIQUE INDEX one_holder ON claims(slot,day) WHERE active=1')


def get_migrations():
    return [ApplicationMigration('0001', migrate)]


class Fixture:
    def __init__(self, app):
        self.store = app.storage

    def handle(self, op, payload, ctx):
        if op == 'health' and ctx.audience == 'internal':
            return {'status': 'ready'}
        if ctx.audience == 'public' and ctx.actor.kind == 'anonymous' and ctx.public_guest:
            actor = ctx.public_guest.guest_id
            if op == 'show_form':
                with closing(sqlite3.connect(self.store.database_path.as_uri()+'?mode=ro', uri=True)) as db:
                    receipts = db.execute('SELECT number FROM claims WHERE actor=? AND active=1', (actor,)).fetchall()
                body = ('<form action="/demo-guest" method="post">'
                        f'<input name="_request_id" value="{uuid4().hex}" type="hidden">'
                        f'<input name="_guest_id" value="{actor}" type="hidden">'
                        '<input name="slot"><input name="day"><button>Submit</button></form>')
                return {'status': 200, 'content_type': 'text/html; charset=utf-8', 'headers': {},
                        'body': body + ''.join(f'<p>Ref {n}</p>' for n, in receipts)}
            assert op == 'submit_form'
        else:
            assert ctx.audience == 'operator' and ctx.actor.kind == 'user'
            actor = 'staff:' + str(ctx.actor.user_id)
        pair = (payload['slot'], payload['day'])
        with self.store.transaction() as db:
            if op == 'inspect_slot':
                return {'occupied': bool(db.execute('SELECT 1 FROM claims WHERE active=1 AND slot=? AND day=?', pair).fetchone())}
            if op == 'release_slot':
                db.execute('UPDATE claims SET active=0 WHERE active=1 AND slot=? AND day=?', pair)
                return {'occupied': False}
            assert op in ('submit_form', 'claim_slot')
            old = db.execute('SELECT slot,day FROM claims WHERE actor=? AND request=?',
                             (actor, ctx.idempotency_key)).fetchone()
            if old:
                return {'status': 'accepted' if tuple(old) == pair else 'conflict'}
            cursor = db.execute('INSERT INTO claims(actor,request,slot,day) VALUES(?,?,?,?) '
                                'ON CONFLICT(slot,day) WHERE active=1 DO NOTHING', (actor, ctx.idempotency_key, *pair))
            return {'status': 'accepted' if cursor.rowcount == 1 else 'capacity_reached'}


def create_service(application):
    return Fixture(application)
