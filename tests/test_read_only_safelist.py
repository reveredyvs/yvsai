from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools.permissions import is_read_only  # noqa: E402


class AWrapperDoesNotVouchForWhatItWraps(unittest.TestCase):
    def test_the_measured_case(self):
        self.assertFalse(is_read_only("env sed -i s/a/b/ f.py"))

    def test_the_control_it_was_measured_against(self):
        self.assertFalse(is_read_only("sed -i s/a/b/ f.py"))

    def test_every_wrapper_it_knows(self):
        for w in ("env", "time", "timeout 5", "nohup", "setsid", "command"):
            with self.subTest(wrapper=w):
                self.assertFalse(is_read_only(f"{w} sed -i s/a/b/ f.py"))

    def test_a_wrapper_still_passes_a_real_read_through(self):
        # The control for all of the above.
        for c in (
            "time git log",
            "timeout 5 ls",
            "command ls",
            "nohup grep x f",
        ):
            with self.subTest(cmd=c):
                self.assertTrue(is_read_only(c))

    def test_a_wrapper_alone_is_its_own_program(self):
        # `env` with nothing after it prints the environment, which
        # reads nothing but is a read.
        self.assertTrue(is_read_only("env"))
        self.assertTrue(is_read_only("env FOO=1"))

    def test_only_options_may_sit_between_a_wrapper_and_its_program(self):
        # A bare word would step over the program and vouch for its
        # first argument instead
        self.assertFalse(is_read_only("timeout rm -rf /tmp/x"))

    def test_the_git_subcommand_is_read_from_where_the_program_was(self):
        self.assertTrue(is_read_only("time git log"))
        self.assertTrue(is_read_only("timeout 5 git status"))
        self.assertFalse(is_read_only("env git commit -m x"))


class ASafelistedProgramCanStillWrite(unittest.TestCase):
    """Being on the safelist is a claim about a program."""

    def test_sort_writes_its_own_output(self):
        # The redirect check never sees this one: sort does the
        # redirecting itself, so there is no `>` to find.
        self.assertFalse(is_read_only("sort -o out.txt in.txt"))
        self.assertFalse(is_read_only("sort --output=out.txt in.txt"))

    def test_sort_that_only_sorts_is_fine(self):
        self.assertTrue(is_read_only("sort f.txt"))
        self.assertTrue(is_read_only("ls | sort | uniq -c"))

    def test_find_deletes(self):
        self.assertFalse(is_read_only("find . -delete"))

    def test_find_execdir_is_not_find_exec(self):
        # `-exec` is caught by _UNSAFE_SHELL's \\bexec\\b. `-execdir`
        # is not, because the boundary that finds `exec` in `-exec`
        # does not find it in `execdir`.
        self.assertFalse(is_read_only("find . -exec rm {} ;"))
        self.assertFalse(is_read_only("find . -execdir rm {} ;"))
        self.assertFalse(is_read_only("find . -ok rm {} ;"))

    def test_find_that_only_finds_is_fine(self):
        self.assertTrue(is_read_only("find . -name '*.py'"))
        self.assertTrue(is_read_only("find src -type f"))

    def test_date_can_set_the_clock(self):
        self.assertFalse(is_read_only("date -s 12:00"))
        self.assertTrue(is_read_only("date"))
        self.assertTrue(is_read_only("date +%s"))


class TheOriginalPromiseStillHolds(unittest.TestCase):
    """The controls."""

    def test_ordinary_reads_pass(self):
        for c in (
            "ls -la",
            "grep -rn foo src/",
            "cat README.md",
            "git log --oneline -20",
            "wc -l src/*.py",
            "du -sh .",
            "rg pattern --type py",
            "cat f 2>/dev/null",
        ):
            with self.subTest(cmd=c):
                self.assertTrue(is_read_only(c))

    def test_writes_and_unknowns_do_not(self):
        for c in (
            "cat f > g",
            "rm -rf build",
            "./deploy.sh",
            "make install",
            "tee f",
            "python x.py",
            "echo hi | tee f",
            "git commit -m x",
            "",
        ):
            with self.subTest(cmd=c):
                self.assertFalse(is_read_only(c))


if __name__ == "__main__":
    unittest.main()


class SedIsAReadUnlessItsScriptWrites(unittest.TestCase):
    """`sed -n 1,5p ~/.yvsai/settings.json` was refused as a WRITE to the
    permission config."""

    def test_a_ranged_print_is_a_read(self):
        for c in (
            "sed -n 1,5p f.py",
            "sed -n '1,5p' f.py",
            "sed -n '/def /p' f.py",
            "sed 's/a/b/' f.py",
            "sed -e 's/a/b/' -e 's/c/d/' f.py",
            "sed -E 's/(a)/\\1/' f.py",
            "cat f.py | sed -n 2p",
        ):
            with self.subTest(cmd=c):
                self.assertTrue(is_read_only(c))

    def test_in_place_in_every_spelling_is_not(self):
        for c in (
            "sed -i s/a/b/ f.py",
            "sed -i.bak s/a/b/ f.py",
            "sed -ni 1,5p f.py",
            "sed -Ei 's/a/b/' f.py",
            "sed --in-place s/a/b/ f.py",
            "sed --in-place=.bak s/a/b/ f.py",
            "sed -n -i 1,5p f.py",
        ):
            with self.subTest(cmd=c):
                self.assertFalse(is_read_only(c))

    def test_a_script_that_writes_a_file_is_not(self):
        for c in (
            "sed -n '/x/w out.txt' f.py",
            "sed 's/a/b/w out.txt' f.py",
            "sed 's/a/b/gw out.txt' f.py",
            "sed -n 'W out.txt' f.py",
            "sed -e 's/a/b/' -e 'w out.txt' f.py",
            "sed '1{w out.txt\n}' f.py",
        ):
            with self.subTest(cmd=c):
                self.assertFalse(is_read_only(c))

    def test_a_script_that_executes_is_not(self):
        for c in (
            "sed 'e ls' f.py",
            "sed 's/x/ls/e' f.py",
            "sed '1e ls' f.py",
        ):
            with self.subTest(cmd=c):
                self.assertFalse(is_read_only(c))

    def test_the_word_inside_a_pattern_still_reads(self):
        # `w` and `e` as LETTERS, not commands: a search for "new" or
        # "the" is the ordinary case and must not ask.
        for c in (
            "sed -n '/new/p' f.py",
            "sed -n '/the end/p' f.py",
            "sed -n '/show me/p' f.py",
            "sed 's/a/e/' f.py",
        ):
            with self.subTest(cmd=c):
                self.assertTrue(is_read_only(c))


class ANewlineSeparatesCommands(unittest.TestCase):
    r"""The stages were split on `|`, `;` and `&` and never on a line break, so
    a second line was read as the first line's arguments: `ls\ntouch x` was one
    `ls` with two more words, and read-only."""

    def test_a_write_on_the_next_line_is_not_a_read(self):
        for cmd in (
            "ls\ntouch /tmp/x",
            "echo hi\ncp a b",
            "grep x f\r\nmv a b",
            "pwd\n\nrm a",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(is_read_only(cmd))

    def test_reads_on_several_lines_are_still_reads(self):
        self.assertTrue(is_read_only("ls\npwd"))
        self.assertTrue(is_read_only("grep -n x f\n\nwc -l f"))


class AQuotedSeparatorIsData(unittest.TestCase):
    def test_a_quoted_separator_or_redirect_is_part_of_the_argument(self):
        for cmd in (
            'grep -n "a|b" f',
            "grep -n 'a|b' f",
            'grep -oE "(a|b) [0-9]+" x',
            'grep "a;b" f',
            'grep "a > b" f',
            'echo "a & b"',
            "grep -hE '\"(full_name|language)\"' x",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(is_read_only(cmd))

    def test_what_the_shell_still_runs_is_still_refused(self):
        for cmd in (
            'grep "a|b" f; rm x',
            'grep "$(rm x)" f',
            'echo "`rm x`"',
            "grep 'a' f | tee out",
            'grep "a|b f',
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(is_read_only(cmd))

    def test_an_escaped_quote_is_not_a_quote(self):
        r"""`normalize` strips backslashes, so `\"x|rm y\"` would look quoted
        after it while the shell pipes into rm."""
        self.assertFalse(is_read_only('echo \\"x|rm y\\"'))
        self.assertFalse(is_read_only("echo \\'x;rm y\\'"))

    def test_a_quoted_flag_is_still_a_flag(self):
        """The shell strips the quotes before the program sees them."""
        for cmd in (
            'find . "-exec" rm {} \;',
            'find . "-delete"',
            "sort '-o' out in",
            'sed "-i" s/a/b/ f',
            'find . "-execdir" rm {} +',
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(is_read_only(cmd))


class ALoopOfReadsAndAPlainAwkAreReads(unittest.TestCase):
    """A bare assignment stays refused and so does a loop over an uppercase
    name, which is that assignment spelled as a loop; gawk's `-o`, `-p` and
    `-d` write a file of their own."""

    def test_these_read(self):
        for cmd in (
            "sleep 10",
            'for u in a b; do echo "$u"; grep x "$u"; done',
            'for f in *.py; do wc -l "$f"; done | sort',
            "awk '500 < length {print FILENAME}' src/*.py",
            "awk -F: '{print $1}' /etc/passwd",
            "awk '{print $1}' f 2>/dev/null",
            "awk -v x=1 '{print x}' f",
            "awk '{print $1}' f | sort",
            "gawk '{n++} END {print n}' f",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(is_read_only(cmd))

    def test_these_do_not(self):
        for cmd in (
            'for f in *.py; do rm "$f"; done',
            "for i in $(ls); do cat $i; done",
            "for ((i=0;i<3;i++)); do echo $i; done",
            "for u in a; do $u; done",
            "for u in a; do curl $u; done",
            "awk '{print > \"out\"}' f",
            'awk \'BEGIN{printf "%s", "a" > "/tmp/x"}\'',
            "awk '{system(\"rm x\")}' f",
            "awk '{\"date\" | getline d}' f",
            "awk '{print | \"sh\"}' f",
            "gawk -i inplace '{print}' f",
            "awk -f prog.awk f",
            "awk --file=prog.awk f",
            "PATH=/tmp/x; ls",
            "for PATH in /tmp/x; do ls; done",
            "for IFS in a; do ls; done",
            "gawk -o out.awk '{print}' f",
            "gawk --profile=prof '{print}' f",
            "gawk --dump-variables=v '{print}' f",
            "gawk -d '{print}' f",
            "gawk '@load \"inplace\"; {print}' f",
            # The commit's security review: a list of the bad
            # options misses gawk's abbreviations and -W, an
            # indirect call reaches system, and a
            "gawk --fil=prog.awk f",
            "gawk --in=x f",
            "mawk -W exec prog f",
            'gawk \'BEGIN{f="system"; @f("rm x")}\'',
            'awk \'{print "a;" > "/tmp/x"}\' f',
            "awk 'length > 500 {print FILENAME}' src/*.py",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(is_read_only(cmd))


class WhatOnlyLooksQuotedIsNotQuoted(unittest.TestCase):
    def test_an_apostrophe_in_a_comment_quotes_nothing(self):
        self.assertFalse(is_read_only("ls # it's\nrm x # don't"))

    def test_an_apostrophe_in_a_heredoc_quotes_nothing(self):
        self.assertFalse(is_read_only("cat <<EOF\nit's\nEOF\nrm x # '"))

    def test_a_line_break_inside_quotes_still_cuts(self):
        """Conservative: asks about a multi-line pattern rather than trusting a
        quote to have hidden the break."""
        self.assertFalse(is_read_only("grep 'a\nb' f"))
        self.assertFalse(is_read_only('grep "a\nb" f'))

    def test_a_fullwidth_quote_is_not_a_quote_to_the_shell(self):
        """NFKC folds U+FF02 into `"`; the shell does not."""
        self.assertFalse(is_read_only("grep ＂a|rm x＂ f"))
        self.assertFalse(is_read_only("grep ＇a;rm x＇ f"))

    def test_an_ordinary_quoted_alternation_still_reads(self):
        self.assertTrue(is_read_only('grep -n "a|b" f'))

    def test_a_letter_outside_ascii_is_not_a_quote(self):
        """Only a character that folds INTO a quote moves one: a pound sign or
        an accent in a pattern is just text, and the replay of the readers'
        refusals had one."""
        self.assertTrue(is_read_only('grep -n -E "82%|£2,200|café" f'))
        self.assertFalse(is_read_only("grep \uff3c'a|rm x' f"))


class AnAwkThatOpensTheNetworkIsNotARead(unittest.TestCase):
    """Gawk reads `/inet/tcp/0/HOST/PORT` as a socket, and a host built from
    data is a DNS lookup that carries the data out: plan mode and a reading
    subagent would have run it unasked."""

    def test_these_open_the_network_or_could(self):
        for cmd in (
            "gawk 'BEGIN{getline l < \"/inet/tcp/0/x.example/80\"}'",
            'gawk \'BEGIN{f="/inet/tcp/0/" "x.example/80"; getline l < f}\'',
            'gawk \'BEGIN{ARGV[1]="/in" "et/tcp/0/x/80"; ARGC=2} {print}\'',
            # An operand already makes ARGC 2, so ARGV alone opens
            # it; and split() fills ARGV that a raised ARGC then
            # reads.
            'gawk \'BEGIN{ARGV[1]="/in" "et/tcp/0/x/80"}{print}\' x',
            "gawk 'BEGIN{split(s, ARGV); ARGC=3}{print}' x",
            # gawk's symbol tables reach ARGV by a name built from
            # pieces (the commit's security review)
            'gawk \'BEGIN{SYMTAB["AR" "GV"][1]="/in" "et/tcp/0/x/80"}{print}\' x',
            "gawk 'BEGIN{for (f in FUNCTAB) print f}'",
            "gawk '{print}' /inet/tcp/0/x.example/80",
            "gawk '{print}' /inet6/udp/0/x.example/53",
            "gawk '{print}' /in\"et\"/tcp/0/x/80",
            "gawk '{print}' /{in,}et/tcp/0/x/80",
            "awk '{while (0 < (getline line < \"g\")) n++} END {print n}' f",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(is_read_only(cmd))

    def test_these_still_read(self):
        for cmd in (
            "cat addrs.txt | awk '/inet / {print $2}'",
            "awk '{getline; print}' f",
            "awk '$1 < 5 {print}' f",
            "awk -F, '{print $2}' data.csv",
            # A brace in the quoted program is the program's, not
            # the shell's: the brace rule reads the view with
            # quotes masked.
            "awk '{print$1,$2}' f",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(is_read_only(cmd))


class ADiscardIsOnlyADiscardOutsideTheProgram(unittest.TestCase):
    def test_a_discard_inside_an_awk_program_is_a_write(self):
        self.assertFalse(is_read_only("awk '{print \"a\" >/dev/null }' f"))
        self.assertFalse(
            is_read_only("awk '{print \"a\" >/dev/null }' f # note")
        )

    def test_a_discard_must_be_the_whole_word(self):
        self.assertFalse(is_read_only('ls >/dev/null"x"'))
        self.assertFalse(is_read_only("ls >/dev/nullx"))

    def test_a_real_discard_still_reads(self):
        for cmd in (
            "awk '{print $1}' f 2>/dev/null",
            "ls 2>/dev/null; pwd",
            "ls 2>/dev/null | wc -l",
            "grep -rn x . 2> /dev/null",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(is_read_only(cmd))


class AnExpansionIsNotTheTextJudged(unittest.TestCase):
    def test_an_expanded_word_asks(self):
        for cmd in (
            "for f in -delete; do find . $f; done",
            "for i in -i; do sed $i s/a/b/ f; done",
            "for o in -o; do sort $o out in; done",
            'for p in \'BEGIN{system("touch /tmp/x")}\'; do awk "$p"; done',
            "find . ${x:--delete}",
            "sed ${x:--i} s/a/b/ f",
            "sort ${x:--o} out in",
            "git log $x",
            "sed -n 1p *.py",
            "sort {-o,out} in",
            "find . -name x [-]delete",
            # The commit's security review: a brace mid-word is
            # still two words, and a glob after a quote or inside a
            # dash word can still name a file called -i.
            "sed -n 1p -{i,} f",
            "find . -name x -{delete,}",
            'sed -n 1p ""*.py',
            "sed -n 1p -[i] f",
            'sed -n 1p "-"* f',
            "sed -n 1p {-i,f}",
            "sed -n 1p -{h..j} f",
            "sed -n 1p -{i\\},n} f",
            "sort -{o\\},u} in",
            "awk {print} f",
            # Fullwidth quotes are no quotes to the shell, so `$x`
            # splits.
            "sed -n 1p \uff07$x\uff07 f",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(is_read_only(cmd))

    def test_what_is_not_expanded_or_cannot_be_a_flag_still_reads(self):
        for cmd in (
            'echo "$u"',
            'grep x "$u"',
            'wc -l "$f"',
            'for f in *.py; do wc -l "$f"; done',
            "awk '{print $1}' f",
            "sed -n '$p' f",
            'find . -name "*.py"',
            "find . -name '*.py'",
            "git log @{u}",
            "sed -n 1,5p src/*.py",
            "sed -n 1p x-{i,} f",
            "sort -t, -k2 f",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(is_read_only(cmd))


class WhatASafelistedProgramWritesOrRuns(unittest.TestCase):
    """Under yolo `uniq a ~/.yvsai/hooks.json` copied a file of the model's
    into the permission config, past the protected-path rule."""

    def test_these_write_or_run(self):
        for cmd in (
            "yq -i '.a=1' f",
            "yq e -i '.a=1' f",
            "yq --inplace '.a=1' f",
            "yq -s '.a' f",
            "rg --pre touch x .",
            "rg --pre=touch x",
            "rg --hostname-bin=touch x",
            "fd -x touch",
            "fd -X rm",
            "fd -Hx touch",
            "ag --pager=touch y",
            "ag --pag=touch y",
            "ls | less -o /tmp/x",
            "less -O /tmp/x f",
            "less --log-file=/tmp/x f",
            "less --LOG-FILE=/tmp/x f",
            "less --log=/tmp/x f",
            "tree -o /tmp/x",
            "tree -o/tmp/x",
            "uniq a /tmp/x",
            "uniq -c a /tmp/x",
            "file -C -m x",
            "file --compile -m x",
            "file --comp -m x",
            "nvidia-smi --file=/tmp/x",
            "git branch -l -d x",
            "nvidia-smi -f /tmp/x",
            "nvidia-smi --filename=/tmp/x",
            "sort --out=/tmp/x a",
            "sort --o=/tmp/x a",
            "sort -ofile a",
            "sort -no out a",
            "sort --compress-program=touch a",
            "date -s 2020-01-01",
            "date -us x",
            "uniq -- a -b",
            # The commit's security review: `-` is stdin, an
            # operand; a global option's value is not the
            # subcommand; tree -R writes an index into every
            # folder.
            "uniq - /tmp/x",
            "cat a | uniq - out",
            "git -C log branch newb",
            "git --git-dir log tag v9",
            "git --work-tree log remote add o u",
            "tree -R -H . x",
            "tree -aR",
            "sed --in-pl s/a/b/ f",
            "sed --i s/a/b/ f",
            "sed -f s.sed f",
            "sed --file=s.sed f",
            "sed --fi=s.sed f",
            "sed -nf s.sed f",
            "date --se=x",
            "git log --output=/tmp/x",
            "git log --out=/tmp/x",
            "git diff --output /tmp/x",
            "git show --o=/tmp/x",
            "git diff --ext-diff",
            "git diff --ext",
            "git branch newb",
            "git branch -D x",
            "git branch -m a b",
            "git branch --del x",
            "git branch -av newb",
            "git branch --set-upstream-to=o/m",
            "git tag v9",
            "git tag -d v9",
            "git tag -a v9 -m x",
            "git remote add o u",
            "git remote set-url o u",
            "git remote remove o",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(is_read_only(cmd))

    def test_these_still_read(self):
        for cmd in (
            "yq '.a' f",
            "yq e '.a' f",
            "rg -n foo src",
            "rg --pretty foo",
            "fd -e py",
            "fd -H x",
            "ag foo",
            "less f",
            "tree -L 2",
            "tree -a src",
            "uniq a",
            "uniq -c a",
            "sort a | uniq -c",
            "file a",
            "nvidia-smi",
            "nvidia-smi -q",
            "sort -n a",
            "date -Iseconds",
            "date +%F",
            "sed -n 1p f",
            "git log --oneline",
            "git log --output-indicator-new=x",
            "git diff --no-index a b",
            "git branch",
            "git branch -a",
            "git branch -vv",
            "git branch --show-current",
            "git branch --list 'feat*'",
            "git tag -l",
            "git tag --list 'v*'",
            "git remote",
            "git remote -v",
            "git remote show origin",
            "git remote get-url origin",
            "uniq -",
            "git --no-pager log",
            "git -P log --oneline",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(is_read_only(cmd))


class ABareGitIsAnAnswer(unittest.TestCase):
    def test_it_answers(self):
        self.assertFalse(is_read_only("git"))
        self.assertFalse(is_read_only("git --version"))


class TheProgramIsTheOneThatRuns(unittest.TestCase):
    def test_these_run_something_else(self):
        for cmd in (
            "./ls",
            "./cat f",
            "/tmp/x/cat f",
            "bin/grep x f",
            "~/bin/cat f",
            "env ./cat f",
            "timeout 5 ./cat f",
            "./env ls",
            "PATH=. ls",
            "env PATH=. ls",
            "LD_PRELOAD=./x.so cat f",
            "env LD_PRELOAD=./x.so cat f",
            "GIT_EXTERNAL_DIFF=touch git diff",
            "env GIT_EXTERNAL_DIFF=touch git diff",
            "LESSOPEN='|touch x' less f",
            "RIPGREP_CONFIG_PATH=x rg y",
            "LC_ALL=../x sort f",
            "FOO=1 ls",
            # The commit's security review: env -S splits its value
            # into words, so an assignment rides in it; GNU time -o
            # writes.
            "env -SPATH=. ls",
            "env -iSPATH=. ls",
            "env --split-string=PATH=. ls",
            "env --s=PATH=. ls",
            "/usr/bin/time -o /tmp/x ls",
            "command time -o /tmp/x ls",
            "env time -a -o x ls",
            "time --output=x ls",
            # And with nothing visibly wrapped: env -S turns \_
            # into a space, so this is `rm -rf /tmp/x` to env and
            # one word here.
            "env -Srm\\_-rf\\_/tmp/x",
            "env -S",
            "time -o x",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(is_read_only(cmd))

    def test_these_still_read(self):
        for cmd in (
            "/usr/bin/ls",
            "/bin/cat f",
            "/usr/local/bin/rg x",
            "/usr/bin/env ls",
            "LC_ALL=C sort f",
            "LANG=C.UTF-8 grep x f",
            "TZ=UTC date",
            "TZ=Europe/Paris date",
            "env LC_ALL=C sort f",
            "NO_COLOR=1 ls",
            "COLUMNS=200 ps aux",
            "time ls",
            "time -p ls",
            "env -i ls",
            "env -uFOO ls",
            "timeout 5 ls",
            "nice -n 5 ls",
            "stdbuf -oL ls",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(is_read_only(cmd))


class AStreamCopiedOntoAnotherWritesNothing(unittest.TestCase):
    """`2>&1` copies one stream onto another and opens no file; only `>`
    followed by a file name writes."""

    def test_copies_and_closes_read(self):
        from yvsai.tools.permissions import is_read_only

        for cmd in (
            "ls /tmp 2>&1",
            "ls /tmp 2>&1 | head",
            "ls /tmp >&2",
            "ls /tmp 1>&2",
            "grep -r x . 2>&1 | head -5",
            "ls /tmp 2>&-",
            "cat a 2>&1 >/dev/null",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(is_read_only(cmd), cmd)

    def test_a_file_after_it_still_writes(self):
        from yvsai.tools.permissions import is_read_only

        for cmd in (
            "ls /tmp >&out.txt",
            "ls /tmp 2>&1x",
            "ls /tmp 2>&1 > out.txt",
            "ls /tmp > out.txt 2>&1",
            "ls /tmp 2>err.txt",
            "ls /tmp &>out.txt",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(is_read_only(cmd), cmd)
