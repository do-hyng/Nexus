"""Chat excerpts mask literal credentials. Examples here are synthetic."""
import json
from itertools import product
from unittest import TestCase

from nexus_desktop import handover, room
from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import providers, team


class Excerpts(TestCase):
    def test_helper_excerpts_hide_cli_arguments_and_bearer_headers(self):
        for form in ("cli --password VALUE --verbose", "cli --api-key 'VALUE' --quiet",
                     "Authorization: BEARER VALUE", '{"Authorization": "bEaReR VALUE"}'):
            with self.subTest(form=form):
                original = form.replace("VALUE", "ExampleOnly")
                self.assertEqual(room.public_text(original, strict=True), form.replace("VALUE", "<secret>"))
                ref = form.replace("VALUE", "${TOKEN}")
                self.assertEqual(room.public_text(ref, strict=True), ref)
        self.assertEqual(room.public_text('cli --password "one two" -v', strict=True),
                         'cli --password "<secret>" -v')
        readable = "Use `--password` to log in.\nparser.add_argument('--password')\ncli --password --help"
        self.assertEqual(room.public_text(readable, strict=True), readable)

    def test_helper_excerpts_stop_at_the_end_of_a_yaml_secret(self):
        for style in ("|-", "|", ">+", ">- # folded", "|2-"):
            with self.subTest(style=style):
                text = f"credentials:\n  password: {style}\n\n    ExampleOnly\n\n    SecondLine\n  database: test"
                expected = "credentials:\n  password: <secret>\n  database: test"
                self.assertEqual(room.public_text(text, strict=True), expected)
                row = {"request": text, "reports": [{"provider": "claude", "text": text}]}
                self.assertEqual(handover.snapshot("", {1: row}, row).count(json.dumps(expected)), 3)
        text = "- password: |2-\n      FirstLine\n    SecondLine\n  database: test"
        self.assertEqual(room.public_text(text, strict=True), "- password: <secret>\n  database: test")

    def test_helper_excerpts_hide_a_whole_word_even_when_screen_masked_only_the_start(self):
        for line in (
            'Authorization=Basic abc123,api_key="Orange561!"',
            'PWD=abc;Password="Purple Orange561!"',
            'PGPASSWORD=demo;passwd={First Orange561!}',
            "DB_PASSWORD = 'Mary''s Orange561!'",
            'MYSQL_PWD="Blue"" Orange561!" mysql',
            'passwd="Blue\\" Orange561!"',
            'DB_PASSWORD={First Orange561!}',
            'password: ab;Orange561!',
            'curl -u user:demo https://example.com;Pwd:"start Orange561!"',
            "'Authorization: Basic abc123',Pwd:'start Orange561!'",
            "MYSQL_PWD=O'Reilly, Pwd='start Orange561!'",
            'API_KEY=abc123,Authorization=Basic Orange561!',
            "postgres://user:O'Orange561!@db,Pwd='abc'",
            'postgres://user:"First Orange561!"@db',
            'postgres://user:Hi?Orange561!@db',
            'postgres://user:Orange561!#abc@db',
            'https://db/?password=abc123,client_secret: {start Orange561!}',
            'curl -u {{ user }}:part{First Orange561!} https://host',
            'postgresql://{{ app.user }}:Orange561!@db/book',
            'postgresql://user:{First Orange561!}@db/book',
        ):
            with self.subTest(line=line):
                row = {"request": line, "reports": [{"provider": "agy", "text": line}]}
                self.assertNotIn("Orange561!", handover.snapshot("", {1: row}, row))
                self.assertIn(line, handover.recap([row], 1))

    def test_an_excerpt_never_reveals_a_value_hidden_on_the_screen(self):
        for first, sep, second in product(
                ("Authorization=Basic abc123", "PGPASSWORD=abc123", "PWD={Red Sky}", "password=example"),
                (",", ";", "&", " "),
                ('api_key="Next Secret987"', 'DB_PASSWORD=O\'Hara987', 'password=Orange987')):
            text = first + sep + second
            if "987" not in room.public_text(text):
                self.assertNotIn("987", room.public_text(text, strict=True), text)

    def test_placeholders_count_only_when_the_whole_value_is_a_placeholder(self):
        for form in ("postgresql://{{ user }}:VALUE@db/book", "curl -u {{ user }}:VALUE https://host",
                     "PWD=VALUE", "Authorization: Basic VALUE"):
            for ref in ("{{ vault_pw }}", "$TOKEN", "%s", "${{ secrets.PW }}"):
                text = form.replace("VALUE", ref)
                self.assertEqual(room.public_text(text, strict=True), text)
                mixed = form.replace("VALUE", ref + "Orange561!")
                self.assertEqual(room.public_text(mixed, strict=True), form.replace("VALUE", "<secret>"))

    def test_helper_settings_hide_the_whole_word_in_a_compact_list(self):
        for line, expected in (
            ('password=abc123,api_key="xyz789"', 'password=<secret>'),
            ('--set auth.password=abc123,auth.api_key="x1"', '--set auth.password=<secret>'),
            ("password=O'ReillySample71,passwd: next", "password=<secret> <secret>"),
            ("password: ab;cd", "password: <secret>"),
            ("Password={Or;ange123};Database=books", "Password=<secret>"),
            ("Password={pw}Extra;Database=books", "Password=<secret>"),
            ("Password={Or;ange=12 3};User ID=app;Pwd=a;Trust Server Certificate=True",
             "Password=<secret> ID=app;Pwd=<secret> Server Certificate=True"),
            ('{"Authorization": "Basic dXNlcjpPcmFuZ2UxMjM="}', '{"Authorization": "Basic <secret>"}'),
        ):
            with self.subTest(line=line):
                self.assertEqual(room.public_text(line, strict=True), expected)
                row = {"request": line, "reports": [{"provider": "claude", "text": line}]}
                self.assertEqual(handover.snapshot("", {1: row}, row).count(json.dumps(expected)), 3)

    def test_a_braced_password_with_digits_is_not_a_template(self):
        text = "DB_PASSWORD={Orange123}\npassword={pw}\npassword=${DB2}\npassword={{ key2 }}"
        expected = text.replace("{Orange123}", "<secret>")
        self.assertEqual(room.public_text(text), expected)
        self.assertEqual(room.public_text(text, strict=True), expected)

    def test_helper_excerpts_hide_the_whole_environment_value_without_changing_display(self):
        for line, value in (("DB_PASSWORD=O'ReillySample42", "O'ReillySample42"),
                            ('DB_PASSWORD=ab"cd"ef', 'ab"cd"ef'),
                            ("DB_PASSWORD={{pw}}#Extra", "{{pw}}#Extra"),
                            ("User ID=app;Password=Orange123;Database=books;Encrypt=True", "Orange123")):
            with self.subTest(line=line):
                expected = line.replace(value, "<secret>")
                self.assertEqual(room.public_text(line), expected)
                expected = expected.partition(";Database=")[0]
                self.assertEqual(room.public_text(line, strict=True), expected)
                row = {"request": line, "reports": [{"provider": "claude", "text": line}]}
                self.assertEqual(handover.snapshot("", {1: row}, row).count(json.dumps(expected)), 3)

    def test_database_and_http_credentials_are_private_to_the_main_ai(self):
        for line, value in (("Server=h;Uid=u;Pwd=Orange123;Database=books", "Orange123;Database=books"),
                            ("PGPASSWORD=Orange123 psql", "Orange123"), ('MYSQL_PWD="Orange123" mysql', "Orange123"),
                            ("passwd=Orange123", "Orange123"), ("Authorization: Basic dXNlcjpPcmFuZ2UxMjM=", "dXNlcjpPcmFuZ2UxMjM="),
                            ("curl -u user:Orange123 https://host/path", "Orange123"),
                            ('curl -u "user:O\'Reilly Sample42" https://host/path', "O'Reilly Sample42"),
                            ('curl -u user:"two words" https://host/path', "two words"),
                            (r'curl -u user:one\"Orange123 https://host/path', r'one\"Orange123'),
                            ("PGPASSWORD=$PW psql", None), ("curl -u user:{{ vault_pw }} https://host/path", None)):
            with self.subTest(line=line):
                expected = line.replace(value, "<secret>") if value else line
                row = {"request": line}
                self.assertEqual(room.public_text(line), line)
                self.assertIn(line, handover.recap([row], 1))
                self.assertIn(json.dumps(expected), handover.snapshot("", {}, row))

    def test_placeholders_survive_settings_addresses_and_reports_on_every_surface(self):
        for ref in ("%s", "%PASS%", "{form.password}", "{}", "${pw}", "$TOKEN", "$env:PW",
                    "{{ vault_pw }}", "${{ secrets.X }}", "<token>", "***"):
            with self.subTest(ref=ref):
                text = (f'password: {ref}\nDB_PASSWORD="{ref}"\nuser=demo password={ref}\n'
                        f'https://user:{ref}@host/x\n<input password={ref} name="x" />')
                row = {"request": text, "reports": [{"provider": "agy", "text": text}]}
                self.assertEqual(room.public_text(text), text)
                self.assertIn(text, room.recall({"turn": 1}, [(1, row)]))
                self.assertEqual(handover.snapshot("", {1: row}, row).count(json.dumps(text)), 3)
        for text in ('f"postgres://{user}:{pw}@{host}/{db}"', '`mongodb://${u}:${p}@${h}`',
                     '"mysql://%s:%s@%s"', 'https://<user>:<token>@github.com/x',
                     'f"host={h} dbname={d} user={u} password={p}"'):
            self.assertEqual(room.public_text(text), text)
            self.assertIn(json.dumps(text), handover.snapshot("", {}, {"request": text}))
        expression = '"host={} user={} password={}".format(...)'
        self.assertEqual(room.public_text(expression), expression)
        self.assertEqual(room.public_text(expression, strict=True), '"host={} user={} password=<secret>')
        mixed = 'mysql://root:{pw}Extra@host\npassword=$PW-Extra\npassword={{ x }}Extra'
        self.assertNotIn("Extra", handover.snapshot("", {}, {"request": mixed}))
        connection = 'user=demo password={{ x }}Extra\nmysql://root:{{ x }}Extra@host'
        self.assertEqual(room.public_text(connection), connection)
        self.assertNotIn("Extra", handover.snapshot("", {}, {"request": connection}))
        label = 'password: {{ x }}, password={{ x }};'
        self.assertIn(json.dumps(label), handover.snapshot("", {}, {"request": label}))

    def test_a_token_in_the_username_does_not_swallow_the_address_or_a_query_setting(self):
        for value in ("${{ secrets.GITHUB_TOKEN }}", "${GITHUB_TOKEN}", "$GITHUB_TOKEN", "{token}", "%s"):
            with self.subTest(value=value):
                url = "https://x-access-token:" + value + "@github.com/x/y.git"
                text = "git remote set-url origin " + url + "\n" + url + "?password=Sample123"
                expected = text.replace("Sample123", "<secret>")
                self.assertEqual(room.public_text(text), expected)
                self.assertIn(json.dumps(expected), handover.snapshot("", {}, {"request": text}))
        text = "https://x-access-token:" + "ghs_abc123" + "@github.com/x"
        self.assertIn(json.dumps("https://x-access-token:<secret>"), handover.snapshot("", {}, {"request": text}))

    def test_connection_examples_in_a_stream_and_search_stay_readable_but_helpers_get_filtered_excerpts(self):
        text = """host=localhost port=5432 dbname=x user=demo password=SampleOnly
password=WordOnly user=demo
user=demo password=One(Two)
mysql://root:X@host/db
postgresql://demo:Tree%40Maple@localhost:5432/db
https://host/a:b@c git@host:repo https://host:123/?a=b:c@d
connect(host=host, password=pw)
password = input("Password: ")
f"postgresql://{user}:{quote_plus(password)}@{host}/{db}"
<Login user={u} password={props.password ?? ""} />
helm install x --set user=app password=$(cat pw)
DATABASE_URL="postgresql://postgres:postgres@localhost:5432/app"
"""
        drafts = []
        col = providers.Collector("claude", on_draft=lambda p, s: drafts.append(s))
        for part in text.splitlines(keepends=True):
            for piece in (part[:-3], part[-3:]):
                col._drafted = 0
                col.draft(piece)
        turn = {"request": text}
        self.assertEqual(drafts[-1], text)
        self.assertIn(text, room.recall({"turn": 1}, [(1, turn)]))
        self.assertIn(text.rstrip(), handover.recap([turn], 1))
        helper = handover.snapshot("", {}, turn)
        for secret in ("SampleOnly", "WordOnly", "One(Two)", "root:X", "Tree%40Maple", "postgres:postgres"):
            self.assertNotIn(secret, helper)
        for visible in ("root:<secret>@host/db", "postgres:<secret>@localhost:5432/app", "https://host/a:b@c git@host:repo"):
            self.assertIn(visible, helper)

    def test_mask_before_clipping_prior_live_and_report_text_without_losing_placeholders(self):
        refs = 'password=%s password=:password password=@password password=$PW password=${PW} password=""'
        code = "password = credential"
        long = "password = " + "Synthetic" * 600
        prior = {"request": "spring.datasource.password = ExampleOnly", "answers": [{"text": long}]}
        live = {"request": refs, "events": [(0, "", code)], "reports": [{"provider": "agy", "text": long}]}
        context = handover.snapshot("", {1: prior}, live)
        self.assertIn(json.dumps(refs), context)
        self.assertIn("spring.datasource.password = <secret>", context)
        self.assertNotIn("Synthetic", context)
        self.assertNotIn("credential", context)
        self.assertIn(code, room.recall({"turn": 1}, [(1, live)]))


class HelperCredentials(DesktopFixture):
    def test_switch_then_delegate_with_settings_in_old_and_new_messages_and_a_report(self):
        for main, helper, earlier in (("claude", "codex", "agy"), ("codex", "agy", "claude"), ("agy", "claude", "codex")):
            with self.subTest(main=main, helper=helper):
                self.state()
                w = self.launch(main, helper, earlier)
                w.save(lambda data: team.set_helper(data, "code", provider=helper))
                instruction = "In examples, use password = getpass()"
                w.save(lambda data: edit_preferences(data, history=main != "agy", instructions=instruction))
                old = ("Check the settings.\nspring.datasource.password = ExampleOnly\n"
                       "cli --password CliOnly\nAuthorization: BEARER HeaderOnly\n"
                       "credentials:\n  password: |-\n    YamlOnly\n  database: test")
                self.send(old, provider=earlier)
                self.idle()
                task = {"role": "code", "task": "Change `password: str = Form(...)`.", "files": ["sample.py"]}
                report = "Updated.\npassword = read_password()\npassword=Literal123"
                self.state(**{main: {"handoffs": [task]}, helper: {"text": report}})
                new = "Now change the border.\npassword = postgres"
                self.send(new, provider=main)
                self.idle()
                request = self.turns(main)[-1]["prompt"]
                self.assertIn(old, request)
                self.assertIn(new, request)
                prompt = self.turns(helper)[-1]["prompt"]
                self.assertIn("Check the settings.", prompt)
                self.assertIn("Now change the border.", prompt)
                self.assertIn("database: test", prompt)
                for word in ("ExampleOnly", "CliOnly", "HeaderOnly", "YamlOnly", "postgres"):
                    self.assertNotIn(word, prompt)
                result = [c["report"] for c in self.calls(main) if "handoff" in c][-1]
                with self.subTest(part="instructions"):
                    self.assertIn(instruction, prompt)
                with self.subTest(part="assignment"):
                    self.assertIn(task["task"], prompt)
                with self.subTest(part="report"):
                    self.assertIn(report.replace("Literal123", "<secret>"), result)
                later = handover.snapshot("", {}, {"reports": [{"provider": helper, "text": result}]})
                self.assertIn("Updated.", later)
                self.assertNotIn("read_password", later)
                w.close()
