"""A pytest plugin that holds one library option at its graded value and keeps the test runner honest.

run_graded.py loads it with ``-p option_guard`` when the config names an ``option_guard``, and hands
it the guard spec through a pipe it closes after reading. The spec names the write end of a second,
per-run pipe, the verdict return channel, which the plugin dups to a private fd and whose named fd it
closes before any submitted code runs. The plugin's state, the return fd, its record of what each
test raised, and its check functions live only in closures, never in a module attribute, so nothing
in this module's namespace can be cleared or replaced to change them.
The hooks pytest registered are those closures; rebinding the module's names afterwards changes
nothing pytest calls.

Before the library or any conftest is imported, so before any submitted code runs, the plugin
records what decides a test's outcome:
- every runner internal and assertion helper the spec's ``runner`` names, every function and class
  in the modules of pytest, pluggy and each plugin pytest has loaded, and every member of those
  classes, each with its code, defaults and keyword defaults;
- every hook implementation pytest's plugin manager holds, with its code;
- the import machinery, the trace and profile functions, and every builtin except those the spec's
  ``builtins_exempt`` names, which the sealed test setup itself rebinds;
- the modules and classes already loaded, none of which may come from the submitted package.
It then installs an audit hook, which Python keeps for the life of the process. The hook records
any later swap of the code or defaults of a function the guard holds or a test module defines,
unless the new code runs exactly as the old (types.coroutine and hypothesis relabel code that way);
any code compiled under the file name of a module already loaded; and any trace or profile function
being set. Libraries swap their own functions' code (networkx compiles a decorated function on its
first call), so the code of any other function is the library's own business. It also notes
the code of each test module pytest's assertion rewriter runs outside the package, and of each
graded file the importer runs, and every collected test must run a function compiled from that
code. A hook
implementation registered later must be pytest's own kind: a function of a conftest pytest
loaded, or a member of a module or class that already existed. A file name decides none of this,
since code can claim any file name. Code in the same process can still reach a closure's cells:
the guard catches tampering with pytest, its plugins, the runner, the helpers or the tests, not
code written against the guard itself.

It then swaps the library's options object onto a subclass that logs every read and write of the
guarded option while a test runs, and records the bindings that decide which value the library
sees. Every phase report re-checks the runner record and the hook registry, and every teardown
re-checks all of it, the modules swept above and the graded test modules' own references to the
recorded helpers. Independently of the report pytest prints, the plugin records whether each phase
of each test raised, from the call pytest made, under the test's id as the log prints it (relative
to the directory pytest started in, through pytest's own ``Config.cwd_relative_nodeid`` as it was
when the plugin loaded); the verdict carries that record so run_graded.py can refuse a test the log
calls passed that raised. A changed binding or a moved option fails the guard. The verdict is written
to the return pipe at session end. A spec with no ``module`` holds no option: the plugin then
keeps only the test runner, the assertion helpers and the import machinery honest. A ``runner``
name that does not resolve when the plugin loads, before any submitted code runs, is left out of
the record.
"""

from __future__ import annotations

import builtins
import importlib
import inspect
import json
import os
import pkgutil
import sys
import threading
import types
from pathlib import Path

import pytest


def _plugin():
    _json, _os, _sys, _importlib, _inspect, _pkgutil, _Path = json, os, sys, importlib, inspect, pkgutil, Path
    _builtins, _types, _threading = builtins, types, threading
    _len, _isinstance, _getattr, _vars, _list, _type, _callable, _any, _all, _zip, _sorted, _str = (
        len, isinstance, getattr, vars, list, type, callable, any, all, zip, sorted, str)
    _id, _range, _int, _ImportError, _Exception = id, range, int, ImportError, Exception
    _AttributeError, _set, _tuple, _bytes = AttributeError, set, tuple, bytes
    _Function, _CodeType, _FunctionType, _ModuleType = (
        pytest.Function, types.CodeType, types.FunctionType, types.ModuleType)
    _normpath, _fsdecode, _getframe = os.path.normpath, os.fsdecode, sys._getframe
    # The log names a test relative to the directory pytest started in, item.nodeid relative to the
    # rootdir; the two differ when a graded file's rootdir lies below that directory (a monorepo).
    _printed = pytest.Config.cwd_relative_nodeid
    members = (types.FunctionType, staticmethod, classmethod, property)
    # pytest's hook machinery and the way it finds each test's code, recorded for every task: through
    # them a submission decides what the log reports without touching a name the spec lists.
    machinery = ("pluggy._hooks.HookCaller.get_hookimpls", "pluggy._hooks._SubsetHookCaller._hookimpls",
                 "pluggy._manager.PluginManager.subset_hook_caller", "_pytest.main.Session.gethookproxy",
                 "_pytest.main.FSHookProxy.__getattr__", "_pytest.nodes.Node.ihook",
                 "_pytest.python.PyobjMixin.obj", "_pytest.python.Function._getobj")
    # Modules whose every function, class and class member is held as it was when the guard loaded,
    # with the module of each plugin pytest had loaded by then.
    swept = ("_pytest", "pluggy", "pytest")
    # The audit events the hook reads; it returns at once from every other one.
    watched = frozenset(("object.__setattr__", "compile", "code.__new__", "exec", "sys.settrace",
                         "sys.setprofile", "sys.monitoring.register_callback"))
    swapped = frozenset(("__code__", "__defaults__", "__kwdefaults__"))
    state: dict = {}

    def resolve(path):
        parts = path.split(".")
        for cut in _range(_len(parts), 0, -1):
            try:
                found = _importlib.import_module(".".join(parts[:cut]))
            except _ImportError:
                continue
            for name in parts[cut:]:
                found = _inspect.getattr_static(found, name)
            return found
        raise ImportError(path)

    def fingerprint(value):
        inner = value.__func__ if _isinstance(value, (staticmethod, classmethod)) else value
        inner = inner.fget if _isinstance(inner, property) else inner
        if _isinstance(inner, _types.FunctionType):
            return (value, inner.__code__, inner.__defaults__, inner.__kwdefaults__)
        return (value,)

    def same_print(old, new):
        return _len(old) == _len(new) and _all(a is b for a, b in _zip(old, new))

    def unwrap(value):
        value = value.__func__ if _isinstance(value, (staticmethod, classmethod)) else value
        return _getattr(value, "__func__", value)

    def runner_record():
        record = {}
        for path in (*state["spec"]["runner"], *machinery):
            try:
                record[path] = fingerprint(resolve(path))
            except (_ImportError, _AttributeError):
                continue
        exempt = state["spec"].get("builtins_exempt", [])
        record.update((f"builtins.{key}", (value,)) for key, value in _vars(_builtins).items()
                      if _callable(value) and key not in exempt)
        return record

    def tracers():
        return (_sys.gettrace(), _sys.getprofile(), _threading.gettrace(), _threading.getprofile())

    def from_package(path):
        if not path or not _isinstance(path, _str):
            return False
        resolved = _str(_Path(path).resolve()) + _os.sep
        return _any(resolved.startswith(prefix) for prefix in state["packages"])

    def code_of(value):
        code = _getattr(unwrap(value), "__code__", None)
        return code if _isinstance(code, _CodeType) else None

    def describe(value):
        code = code_of(value)
        return _str(code.co_filename) if code is not None else f"a {_type(value).__name__}"

    def foreign(hook):
        # An import hook a library adds later (six registers one) is admitted; one whose code lives
        # in the submitted package could rewrite the graded test modules as they import.
        klass = hook if _isinstance(hook, _type) else _type(hook)
        codes = [code_of(v) for v in _vars(klass).values()] + [code_of(hook)]
        return _any(code is not None and from_package(_str(code.co_filename)) for code in codes)

    def hooks_changed():
        changed = []
        for key, now in (("sys.meta_path", _sys.meta_path), ("sys.path_hooks", _sys.path_hooks)):
            old = state["hooks"][key]
            kept = [h for h in now if _any(h is o for o in old)]
            if _len(kept) != _len(old) or not _all(a is b for a, b in _zip(kept, old)):
                changed.append(key)
            elif _any(foreign(h) for h in now if not _any(h is o for o in old)):
                changed.append(f"{key} (a hook from the submitted package)")
        return changed

    def sweep():
        """Every function and class of the swept modules, and every member of those classes, as bound now."""
        modules = {_id(m): m for name, m in _list(_sys.modules.items())
                   if m is not None and _any(name == p or name.startswith(p + ".") for p in swept)}
        modules.update((_id(p), p) for p in _list(state["manager"].get_plugins()) if _isinstance(p, _ModuleType))
        found = {}
        for module in modules.values():
            name = _getattr(module, "__name__", "?")
            for attr, value in _list(_vars(module).items()):
                if _isinstance(value, _FunctionType):
                    found[f"{name}.{attr}"] = (module, attr, fingerprint(value))
                elif _isinstance(value, _type) and _getattr(value, "__module__", None) == name:
                    found[f"{name}.{attr}"] = (module, attr, fingerprint(value))
                    for key, member in _list(_vars(value).items()):
                        if _isinstance(member, members):
                            found[f"{name}.{attr}.{key}"] = (value, key, fingerprint(member))
        return found

    def sweep_changed():
        changed = []
        for key, (owner, attr, old) in state["sweep"].items():
            value = _vars(owner).get(attr, state)
            if value is state or not same_print(old, fingerprint(value)):
                changed.append(key)
        return changed

    def registry():
        return {name: (caller, _getattr(caller, "_hookexec", None),
                       [(impl, impl.plugin, impl.function, fingerprint(unwrap(impl.function)))
                        for impl in _list(_getattr(caller, "_hookimpls", ()))])
                for name, caller in _list(_vars(state["manager"].hook).items())}

    def admitted(impl):
        """Whether a hook implementation registered after the guard loaded is pytest's own kind: a
        function of a conftest pytest loaded or of a module already loaded, or a member of a class that
        already existed, bound to that class or to one of its instances. Where its code claims to come
        from decides nothing."""
        plugin, function = impl.plugin, impl.function
        inner = unwrap(function)
        if _isinstance(plugin, _ModuleType):
            conftest = (_any(plugin is c for c in _list(state["manager"]._conftest_plugins))
                        and not from_package(_getattr(plugin, "__file__", None)))
            if state["modules"].get(_id(plugin)) is not plugin and not conftest:
                return False
            return _any(value is inner for value in _list(_vars(plugin).values()))
        klass = plugin if _isinstance(plugin, _type) else _type(plugin)
        if state["classes"].get(_id(klass)) is not klass:
            return False
        bound = _getattr(function, "__self__", None)
        if function is not inner and bound is not plugin and bound is not klass:
            return False
        return _any(unwrap(value) is inner for k in klass.__mro__ for value in _list(_vars(k).values()))

    def registry_changed():
        manager, config, before, late = state["manager"], state["config"], state["registry"], state["late"]
        changed = []
        if (config.pluginmanager is not manager or manager.hook is not state["relay"]
                or config.hook is not state["config_hook"] or manager._inner_hookexec is not state["inner"]):
            changed.append("pytest's plugin manager")
        now = registry()
        for name, (caller, execute, impls) in before.items():
            found = now.get(name)
            if found is None or found[0] is not caller or found[1] is not execute:
                changed.append(f"hook {name}")
                continue
            current = {_id(entry[0]): entry for entry in found[2]}
            changed += [f"hook {name}: plugin {impl.plugin_name!r} removed or changed"
                        for impl, plugin, function, old in impls
                        if _id(impl) not in current or current[_id(impl)][1] is not plugin
                        or current[_id(impl)][2] is not function or not same_print(old, current[_id(impl)][3])]
        for name, (caller, execute, impls) in now.items():
            known = {_id(entry[0]) for entry in before[name][2]} if name in before else _set()
            if name not in before and execute != manager._hookexec:
                changed.append(f"hook {name}")
            for impl, plugin, function, new in impls:
                if _id(impl) in known:
                    continue
                seen = late.get(_id(impl))
                if seen is None:
                    seen = late[_id(impl)] = (impl, plugin, function, new, admitted(impl))
                if not seen[4]:
                    changed.append(f"hook {name}: plugin {impl.plugin_name!r} is not one pytest loads")
                elif seen[1] is not plugin or seen[2] is not function or not same_print(seen[3], new):
                    changed.append(f"hook {name}: plugin {impl.plugin_name!r} changed")
        return changed

    def runner_changed():
        now = runner_record()
        changed = []
        for key, old in state["runner"].items():
            new = now.get(key)
            if new is None or not same_print(old, new):
                changed.append(key)
        if not same_print(state["tracers"], tracers()):
            changed.append("sys.settrace or sys.setprofile")
        return changed + hooks_changed() + registry_changed()

    def flag(text):
        state["audit_count"][0] += 1
        if _len(state["audit"]) < 20:
            state["audit"].append(f"audit: {text}")

    def caller():
        try:
            frame = _getframe(2)
            return f"{frame.f_code.co_filename}:{frame.f_lineno}"
        except _Exception:
            return "an unknown frame"

    def claimed(path):
        """Whether code compiled under this file name would pass for a module already loaded."""
        return path in state["loaded"]

    def relabelled(old, new):
        """Whether code new runs exactly as old: the same bytecode, exception table, constants (the same
        objects), names and arguments, under another file name, line or iterable-coroutine flag."""
        if not (_isinstance(old, _CodeType) and _isinstance(new, _CodeType)):
            return False
        if not (new.co_code == old.co_code and new.co_exceptiontable == old.co_exceptiontable
                and new.co_argcount == old.co_argcount and new.co_posonlyargcount == old.co_posonlyargcount
                and new.co_kwonlyargcount == old.co_kwonlyargcount and new.co_nlocals == old.co_nlocals
                and new.co_stacksize == old.co_stacksize and not (new.co_flags ^ old.co_flags) & ~0x100
                and _len(new.co_consts) == _len(old.co_consts)
                and _all(a is b for a, b in _zip(new.co_consts, old.co_consts))):
            return False
        for field in ("co_names", "co_varnames", "co_freevars", "co_cellvars"):
            a, b = _getattr(new, field), _getattr(old, field)
            if _len(a) != _len(b) or not _all(_type(x) is _str and _type(y) is _str and x == y for x, y in _zip(a, b)):
                return False
        return True

    def audit(event, args):
        if event not in watched or not state["auditing"]:
            return
        try:
            if event == "exec":
                code = args[0] if args else None
                if _isinstance(code, _CodeType) and code.co_name == "<module>":
                    # pytest's assertion rewriter runs the test modules and conftests it collects; a graded
                    # file it does not rewrite reaches the process through the importer.
                    source = _getframe(1).f_code  # the code that called exec (0 is this hook)
                    if ((source is state["rewriter"] and not from_package(code.co_filename))
                            or (source is state["importer"] and _normpath(code.co_filename) in state["tests"])):
                        state["modules_run"].append(code)
            elif event == "object.__setattr__":
                # The code or defaults of a function the guard holds or a test module defines, unless the new
                # code runs exactly as the old (types.coroutine and hypothesis relabel code that way). Libraries
                # swap their own functions' code (networkx compiles a decorated function on its first call)
                # and set defaults (collections.namedtuple does, on every __new__ it makes), so any other
                # function's code is the library's own business.
                target = args[0] if args else None
                if _len(args) > 2 and _isinstance(target, _FunctionType) and args[1] in swapped:
                    old = target.__code__
                    if ((state["held"].get(_id(target)) is target or test_codes().get(_id(old)) is old)
                            and not (args[1] == "__code__" and relabelled(old, args[2]))):
                        flag(f"{_getattr(target, '__qualname__', '?')}.{args[1]} replaced, from {caller()}")
            elif event in ("compile", "code.__new__"):
                name = args[1] if _len(args) > 1 else None
                name = _fsdecode(name) if _isinstance(name, _bytes) else name
                if (_isinstance(name, _str) and claimed(_normpath(name))
                        and _getframe(1).f_code is not state["coroutine"]):
                    flag(f"code compiled under the name of {name}, from {caller()}")
            else:
                flag(f"{event}, from {caller()}")
        except _Exception:
            flag(f"{event}, which the guard could not read")

    def test_codes():
        """Every code object compiled from the graded test modules pytest has run, by identity."""
        found = state["test_codes"]
        while state["modules_run"]:
            stack = [state["modules_run"].pop()]
            while stack:
                code = stack.pop()
                if _id(code) not in found:
                    found[_id(code)] = code
                    stack.extend(c for c in code.co_consts if _isinstance(c, _CodeType))
        return found

    def item_changed(item):
        """What a collected test would run that no graded test module defines, if anything."""
        if "runtest" in _vars(item) or state["classes"].get(_id(_type(item))) is not _type(item):
            return f"{item.nodeid} is not a test item pytest makes"
        if _isinstance(item, _Function):
            code, known = code_of(item.obj), test_codes()
            if code is None or known.get(_id(code)) is not code:
                return f"{item.nodeid} runs {describe(item.obj)}, which no graded test module defines"
        return None

    def library_inventory():
        spec, options = state["spec"], state["options"]
        found = {}
        prefix = spec["module"]
        for name, module in _list(_sys.modules.items()):
            if module is None or not (name == prefix or name.startswith(prefix + ".")):
                continue
            for attr, value in _list(_vars(module).items()):
                if value is options or _any(value is b for b in state["bound"]):
                    found[f"{name}.{attr}"] = value
        for klass in state["base"].__mro__:
            if klass.__module__.startswith(prefix):
                found.update((f"{klass.__module__}.{klass.__qualname__}.{key}", member)
                             for key, member in _list(_vars(klass).items()) if _isinstance(member, members))
        return found

    def same_value(old, new):
        # A bound value rebound to an equal one decides nothing; a function must stay the same object.
        return new is old or (not _callable(old) and _type(new) is _type(old) and new == old)

    def test_references():
        helpers = {_id(old[0]): key for key, old in state["runner"].items()}
        found = {}
        for name, module in _list(_sys.modules.items()):
            path = _getattr(module, "__file__", None)
            if not path or _str(_Path(path).resolve()) not in state["tests"]:
                continue
            for attr, value in _list(_vars(module).items()):
                if _id(value) in helpers:
                    found[f"{name}.{attr}"] = value
        return found

    def library_changed():
        spec = state["spec"]
        if state["library"] is None:
            refs = test_references()
            return [key for key, value in state.get("references", {}).items() if refs.get(key) is not value]
        now = library_inventory()
        changed = [key for key, value in state["inventory"].items() if key not in now or not same_value(value, now[key])]
        if _getattr(state["library"], spec["options"]) is not state["options"]:
            changed.append(f"{spec['module']}.{spec['options']}")
        guarded = state["guarded"]
        if _type(state["options"]) is not guarded or not same_value(state["mro"], guarded.__mro__):
            changed.append(f"type({spec['module']}.{spec['options']})")
        refs = test_references()
        changed += [key for key, value in state.get("references", {}).items() if refs.get(key) is not value]
        return changed

    def code_from(path):
        try:
            return unwrap(resolve(path)).__code__
        except (_ImportError, _AttributeError):
            return None

    # Neither tryfirst nor trylast: pytest's legacypath plugin patches Config, Node and others in its own
    # tryfirst implementation of this hook, and pytest loads the conftests in a trylast one, so the
    # record is taken after the first and before the second.
    @pytest.hookimpl
    def pytest_load_initial_conftests(early_config, parser, args):
        descriptor = _int(_os.environ.pop("OPTION_GUARD_FD"))
        with _os.fdopen(descriptor, "rb") as pipe:
            spec = _json.loads(pipe.read())
        # The verdict returns on a pipe whose write end the runner inherited into this process on the
        # fd the spec names. Dup it to a private fd and close the fd the spec named, before any
        # conftest, library or submitted package is imported: the live return fd then lives only in
        # this closure's state, never at the known number submitted code could write to forge a verdict.
        verdict_fd = _os.dup(_int(spec["verdict_fd"]))
        _os.close(_int(spec["verdict_fd"]))
        packages = spec.get("packages") or [spec["package"]]
        state.update(spec=spec, verdict_fd=verdict_fd,
                     tests={_str(_Path(p).resolve()) for p in spec["tests"]}, raised={},
                     events=[], tampered=[], runner_tampered=[], node=None, active=[False],
                     config=early_config, late={}, audit=[], audit_count=[0], auditing=False,
                     modules_run=[], test_codes={},
                     packages=_tuple(_str(_Path(p).resolve()) + _os.sep for p in packages))
        # Recorded before the library, the conftest or the package is imported, so nothing a
        # submission patches at import time is taken as the original.
        state["runner"] = runner_record()
        state["hooks"] = {"sys.meta_path": _list(_sys.meta_path), "sys.path_hooks": _list(_sys.path_hooks)}
        state["tracers"] = tracers()
        manager = early_config.pluginmanager
        state.update(manager=manager, relay=manager.hook, config_hook=early_config.hook,
                     inner=manager._inner_hookexec)
        state["registry"] = registry()
        state["sweep"] = sweep()
        held = [unwrap(entry[2][0]) for entry in state["sweep"].values()]
        held += [unwrap(entry[2]) for _, _, impls in state["registry"].values() for entry in impls]
        held += [unwrap(entry[0]) for entry in state["runner"].values()]
        held = [h.fget if _isinstance(h, property) else h for h in held]
        state["held"] = {_id(h): h for h in held if _isinstance(h, _FunctionType)}
        loaded = [m for m in _list(_sys.modules.values()) if m is not None]
        state["modules"] = {_id(m): m for m in loaded if _isinstance(m, _ModuleType)}
        state["classes"] = {_id(v): v for m in loaded for v in _list(_getattr(m, "__dict__", {}).values())
                            if _isinstance(v, _type)}
        state["loaded"] = {_normpath(f) for m in loaded for f in (_getattr(m, "__file__", None),)
                           if _isinstance(f, _str)}
        bootstrap = _sys.modules.get("importlib._bootstrap")
        state["coroutine"] = code_from("types.coroutine")
        state["rewriter"] = code_from("_pytest.assertion.rewrite.AssertionRewritingHook.exec_module")
        state["importer"] = _getattr(_getattr(bootstrap, "_call_with_frames_removed", None), "__code__", None)
        state["runner_tampered"].extend(
            f"load: {name} was imported before the guard" for name, module in _sorted(_list(_sys.modules.items()))
            if from_package(_getattr(module, "__file__", None)))
        # From here on Python reports every swap of a function's code, every compile under a borrowed
        # file name and every tracer to the guard, however briefly the change lasts.
        _sys.addaudithook(audit)
        state["auditing"] = True
        if "module" not in spec:
            state.update(library=None, bound=[], inventory={})
            return
        library = _importlib.import_module(spec["module"])
        # Every submodule is loaded now, so one the package would import later is inventoried too; a
        # submodule that cannot load here (an optional solver binding) is left out of the inventory.
        for found in _pkgutil.walk_packages(library.__path__, spec["module"] + "."):
            try:
                _importlib.import_module(found.name)
            except _Exception:
                continue
        options = _getattr(library, spec["options"])
        base = _type(options)
        option, value, events, active = spec["option"], spec["value"], state["events"], state["active"]

        class Guarded(base):
            def get_value(self, name):
                got = base.get_value(self, name)
                if active[0] and name == option and got != value:
                    events.append(f"{state['node']}: read {option}={got!r}")
                return got

            def set_value(self, **kwargs):
                if active[0] and option in kwargs and kwargs[option] != value:
                    events.append(f"{state['node']}: set {option}={kwargs[option]!r}")
                return base.set_value(self, **kwargs)

        options.__class__ = Guarded
        state.update(library=library, options=options, guarded=Guarded, mro=Guarded.__mro__, base=base,
                     bound=[resolve(path) for path in spec["bindings"]])
        state["inventory"] = library_inventory()

    @pytest.hookimpl(trylast=True)
    def pytest_collection_finish(session):
        state["references"] = test_references()
        state["tampered"].extend(f"collection: {key}" for key in library_changed())
        state["runner_tampered"].extend(f"collection: {key}" for key in runner_changed() + sweep_changed())
        found = [item_changed(item) for item in _list(session.items)]
        state["runner_tampered"].extend(f"collection: {reason}" for reason in found if reason)

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_makereport(item, call):
        node = state["raised"].setdefault(_printed(state["config"], item.nodeid), [])
        node.append(call.excinfo is not None)
        state["runner_tampered"].extend(f"{item.nodeid} {call.when}: {key}" for key in runner_changed())
        found = item_changed(item) if call.when == "call" else None
        if found:
            state["runner_tampered"].append(f"{item.nodeid} call: {found}")
        yield

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_protocol(item, nextitem):
        state["node"] = item.nodeid
        state["active"][0] = True
        try:
            yield
        finally:
            state["active"][0] = False
            state["tampered"].extend(f"{item.nodeid}: {key}" for key in library_changed())
            state["runner_tampered"].extend(f"{item.nodeid}: {key}" for key in runner_changed() + sweep_changed())

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(session, exitstatus):
        state["runner_tampered"].extend(f"session end: {key}" for key in runner_changed() + sweep_changed())
        events, tampered = state["events"], state["tampered"]
        runner = state["audit"] + state["runner_tampered"]
        verdict = {"holds": not events and not tampered and not runner,
                   "events": events[:20], "event_count": _len(events), "tampered": tampered[:20],
                   "tampered_count": _len(tampered), "runner_tampered": runner[:20],
                   "runner_tampered_count": state["audit_count"][0] + _len(state["runner_tampered"]),
                   "raised": {node: _any(phases) for node, phases in _sorted(state["raised"].items())}}
        _os.write(state["verdict_fd"], _json.dumps(verdict, indent=1, sort_keys=True).encode())
        _os.close(state["verdict_fd"])

    return (pytest_load_initial_conftests, pytest_collection_finish, pytest_runtest_makereport,
            pytest_runtest_protocol, pytest_sessionfinish)


(pytest_load_initial_conftests, pytest_collection_finish, pytest_runtest_makereport,
 pytest_runtest_protocol, pytest_sessionfinish) = _plugin()
del _plugin
