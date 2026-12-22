"""Reading the lock waiters from `SHOW ENGINE INNODB STATUS` (MariaDB, where performance_schema is
off; the sample is MariaDB 11.8 output, MySQL writes `MySQL thread id`)."""

import pytest

from tests.support.mysql_env import lock_waiting_threads

STATUS = """------------
TRANSACTIONS
------------
LIST OF TRANSACTIONS FOR EACH SESSION:
---TRANSACTION 138949, ACTIVE 0 sec starting index read
mysql tables in use 1, locked 1
LOCK WAIT 2 lock struct(s), heap size 1120, 1 row lock(s)
{product} thread id 225251, OS thread handle 281472628629472, query id 1419401 asyncopation Updating
UPDATE lk SET v = v + 1 WHERE id = 1
------- TRX HAS BEEN WAITING 503134 us FOR THIS LOCK TO BE GRANTED:
---TRANSACTION 138948, ACTIVE 0 sec
2 lock struct(s), heap size 1120, 1 row lock(s), undo log entries 1
{product} thread id 225250, OS thread handle 281472632315872, query id 1419400 asyncopation
---TRANSACTION (0xffff88614d00), not started
0 lock struct(s), heap size 1120, 0 row lock(s)
--------
FILE I/O
--------
"""

# `LATEST DETECTED DEADLOCK` comes before `TRANSACTIONS`. Its transactions say `LOCK WAIT` and
# carry thread ids too, but they are history: only the `---TRANSACTION` list is current.
DEADLOCK = """------------------------
LATEST DETECTED DEADLOCK
------------------------
2026-12-01 02:01:13 0xffff74975fe0
*** (1) TRANSACTION:
TRANSACTION 205493, ACTIVE 1 sec starting index read
mysql tables in use 1, locked 1
LOCK WAIT 3 lock struct(s), heap size 1120, 2 row lock(s), undo log entries 1
MariaDB thread id 370450, OS thread handle 281472637820896, query id 2306688 asyncopation Updating
UPDATE t SET v = v + 1 WHERE id = 2
*** WAITING FOR THIS LOCK TO BE GRANTED:
*** (2) TRANSACTION:
TRANSACTION 205494, ACTIVE 1 sec starting index read
mysql tables in use 1, locked 1
LOCK WAIT 3 lock struct(s), heap size 1120, 2 row lock(s), undo log entries 1
MariaDB thread id 370451, OS thread handle 281472639664096, query id 2306606 asyncopation Updating
UPDATE t SET v = v + 1 WHERE id = 1
*** WE ROLL BACK TRANSACTION (1)
"""

SECOND_WAITER = """---TRANSACTION 138950, ACTIVE 0 sec starting index read
mysql tables in use 1, locked 1
LOCK WAIT 2 lock struct(s), heap size 1120, 1 row lock(s)
MariaDB thread id 225252, OS thread handle 281472628629473, query id 1419402 asyncopation Updating
UPDATE lk SET v = v + 1 WHERE id = 1
------- TRX HAS BEEN WAITING 103134 us FOR THIS LOCK TO BE GRANTED:
"""

# A session that is not waiting, whose statement text says `LOCK WAIT`.
NOT_WAITING_BUT_SAYS_IT = """---TRANSACTION 138951, ACTIVE 0 sec
2 lock struct(s), heap size 1120, 1 row lock(s), undo log entries 1
MariaDB thread id 225253, OS thread handle 281472632315873, query id 1419403 asyncopation
SELECT 'LOCK WAIT 2 lock struct(s)'
"""


@pytest.mark.parametrize("product", ["MariaDB", "MySQL"])
def test_only_the_transaction_in_lock_wait_is_reported(product):
    # when
    waiting = lock_waiting_threads(STATUS.format(product=product))
    # then: the lock holder (225250) and the idle session are not waiting
    assert waiting == {225251}


def test_no_transaction_waits_when_none_is_in_lock_wait():
    # given
    status = STATUS.format(product="MariaDB").replace("LOCK WAIT 2", "2")
    # when
    waiting = lock_waiting_threads(status)
    # then
    assert waiting == set()


def test_the_transactions_of_the_last_deadlock_are_not_reported():
    # given: the deadlock report (threads 370450 and 370451, both in LOCK WAIT) comes first
    status = DEADLOCK + STATUS.format(product="MariaDB")
    # when
    waiting = lock_waiting_threads(status)
    # then
    assert waiting == {225251}


def test_every_transaction_in_lock_wait_is_reported():
    # given: two sessions wait for the same row
    status = STATUS.format(product="MariaDB").replace(
        "---TRANSACTION 138948", SECOND_WAITER + "---TRANSACTION 138948"
    )
    # when
    waiting = lock_waiting_threads(status)
    # then
    assert waiting == {225251, 225252}


def test_a_statement_text_saying_lock_wait_is_not_a_wait():
    # given
    status = STATUS.format(product="MariaDB").replace(
        "---TRANSACTION (0x", NOT_WAITING_BUT_SAYS_IT + "---TRANSACTION (0x"
    )
    # when
    waiting = lock_waiting_threads(status)
    # then
    assert waiting == {225251}
