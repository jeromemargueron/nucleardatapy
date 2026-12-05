"""Random EoS sampling with nucleardatapy.
Rank 0 only distributes seeds; each worker writes its own part file.
The merge is also done with MPI: every worker compresses its own EoSs, rank 0 joins them."""
import os, copy, json, gzip, time, shutil
from collections import Counter
import nucleardatapy as nuda

nuda.env.verb = False

COMMON_KEYS = ("eos_layers", "den_tr", "pre_tr", "eps_tr", "cs2_tr",
               "den_unit", "pre_unit", "eps_unit", "cs2_unit")
EOS_KEYS = ("den_random_extrapolation", "cs2_random_extrapolation",
            "den_tot", "pre_tot", "eps_tot", "cs2_tot")


def to_json(x):
    """Convert numpy objects to plain Python objects."""
    if hasattr(x, "tolist"):
        return x.tolist()
    if isinstance(x, dict):
        return {k: to_json(v) for k, v in x.items() if k != "seed"}  # seed is stored per EoS
    if isinstance(x, (list, tuple)):
        return [to_json(v) for v in x]
    return x


def generate_one_eos(eos_object, seed, layer_to_update):
    """Return (entry or None, info)."""
    t0, c0 = time.perf_counter(), time.process_time()
    entry, error = None, None
    try:
        eos_obj = copy.deepcopy(eos_object)
        eos_obj[layer_to_update].setdefault("extrapolation_parameters", {})["seed"] = seed
        eos = nuda.eos.setupCSEoS(eos_object=eos_obj, full_outputs=False)
        eos.Final_EoS()
        values = {k: to_json(getattr(eos, k, None)) for k in COMMON_KEYS + EOS_KEYS}
        if any(values[k] is None for k in ("den_tot", "pre_tot", "eps_tot", "cs2_tot")):
            error = "missing EoS data"
        else:
            entry = {"seed": seed, **{k: v for k, v in values.items() if v is not None}}
    except Exception as exc:
        error = f"{type(exc).__name__}: {str(exc)[:80]}"
    info = {"seed": seed, "ok": entry is not None, "error": error,
            "time": time.perf_counter() - t0, "cpu": time.process_time() - c0}
    return entry, info


def write_gz(path, obj):
    with gzip.open(path, "wt", compresslevel=5) as f:     # much faster than the default 9
        json.dump(obj, f)


def split(dicts):
    """Split dictionaries into (identical part, list of differing parts), at any depth."""
    common, rest = {}, [{} for _ in dicts]
    for k in dict.fromkeys(k for d in dicts for k in d):
        values = [d[k] for d in dicts if k in d]
        everywhere = len(values) == len(dicts)
        if everywhere and len({json.dumps(v, sort_keys=True) for v in values}) == 1:
            common[k] = values[0]
        elif everywhere and all(isinstance(v, dict) for v in values):
            shared, others = split(values)
            if shared:
                common[k] = shared
            for r, other in zip(rest, others):
                if other or not shared:
                    r[k] = other
        else:
            for r, d in zip(rest, dicts):
                if k in d:
                    r[k] = d[k]
    return common, rest


def merge(a, b):
    """Inverse of split: put the common and the differing parts back together."""
    out = dict(a)
    for k, v in b.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out




def prepare_part(part_file):
    """Done by every rank on its own EoSs: split off the common quantities and
    compress the rest into a fragment of the final EoS file."""
    with open(part_file) as f:
        entries = [json.loads(line) for line in f]
    if not entries:
        return None
    common, differing = split([{k: e[k] for k in COMMON_KEYS if k in e} for e in entries])
    names = [f"eos_{e['seed']}" for e in entries]
    body = ",".join(
        f'"{n}":' + json.dumps({k: v for k, v in e.items() if k not in COMMON_KEYS})
        for n, e in zip(names, entries))
    fragment = part_file + ".gz"
    with gzip.open(fragment, "wt", compresslevel=5) as f:
        f.write(body)
    return {"fragment": fragment, "common": common, "differing": dict(zip(names, differing)),
            "seeds": [e["seed"] for e in entries]}


def save(prefix, eos_object, results, infos, wall, t_merge, n_ranks):
    """Done by rank 0: join the fragments and write the metadata files."""
    results = [r for r in results if r is not None]

    # gzip files can be concatenated byte by byte: nothing is decompressed here
    eos_file = f"{prefix}_eos.json.gz"
    with open(eos_file + ".tmp", "wb") as out:
        out.write(gzip.compress(b"{"))
        for i, r in enumerate(results):
            if i:
                out.write(gzip.compress(b","))
            with open(r["fragment"], "rb") as f:
                shutil.copyfileobj(f, out)
        out.write(gzip.compress(b"}"))
    os.replace(eos_file + ".tmp", eos_file)

    # common to all ranks, then add back what differs between ranks
    common, rank_diff = split([r["common"] for r in results])
    differing, seeds = {}, []
    for r, extra in zip(results, rank_diff):
        seeds += r["seeds"]
        for name, d in r["differing"].items():
            full = merge(extra, d)
            if full:
                differing[name] = full
    seed_of = {f"eos_{s}": {"seed":s} for s in sorted(seeds)}          # eos_id -> seed (successful EoSs only)
    write_gz(f"{prefix}_eos_metadata.json.gz",
             {"eos_object": to_json(eos_object), "n_eos": len(seeds),
              "eos_ids": seed_of,                               # {"eos_0": 0, "eos_3": 3, ...}
              "common": common,                               # identical in all EoSs
              "differences": differing})
    for r in results:
        os.remove(r["fragment"])

    merge_s = time.perf_counter() - t_merge
    n_workers = max(n_ranks - 1, 1)
    busy = sum(i["time"] for i in infos)
    cpu = sum(i["cpu"] for i in infos)
    allocated = (wall + merge_s) * n_ranks / 3600     # all ranks, sampling + merge
    summary = {"n_computed": len(infos), "n_saved": len(seeds),
               "n_failed": len(infos) - len(seeds),
               "n_ranks": n_ranks, "n_workers": n_workers,
               "wall_hours": wall / 3600,             # sampling only
               "merge_hours": merge_s / 3600,         # parallel compression + joining
               "allocated_core_hours": allocated,
               "busy_core_hours": busy / 3600,        # elapsed time spent on seeds
               "cpu_core_hours": cpu / 3600,          # CPU time of those seeds
               "parallel_efficiency": busy / (wall * n_workers),
               "core_hours_per_1000_eos": allocated / len(seeds) * 1000 if seeds else None,
               "errors": dict(Counter(i["error"] for i in infos if i["error"]))}
    write_gz(f"{prefix}_cpu_metadata.json.gz", {"summary": summary, "per_seed": infos})
    print(json.dumps(summary, indent=2))


def CSEOSSampler(eos_object, n_target, nmax_iteration=None, fname="random_eoss",
                 output_folder="output", layer_to_update="outer_core", mpi=False):
    """Stop at n_target successful EoSs or after nmax_iteration seeds (None = no limit).
    mpi=False: serial loop, mpi4py is never imported.
    mpi=True : master/worker run, to be launched with mpirun -n N (N >= 2 to get workers)."""
    if mpi:
        from mpi4py import MPI           # ImportError here is intended: mpi=True was requested
        comm = MPI.COMM_WORLD
        rank, size = comm.Get_rank(), comm.Get_size()
    else:           
        if int(os.environ.get("OMPI_COMM_WORLD_SIZE", os.environ.get("PMI_SIZE", "1"))) > 1:
            raise RuntimeError("You are using 'mpirun -np Ncpus python': Running under mpirun but the argument mpi=False: pass mpi=True \n Or use mpi=False")
        MPI = comm = None
        rank, size = 0, 1
        MPI = comm = None
        rank, size = 0, 1
    n_workers = max(size - 1, 1)

    os.makedirs(output_folder, exist_ok=True)
    prefix = os.path.join(output_folder, fname)

    def part_file(r):
        return f"{prefix}_part{r}.jsonl"

    def run_seed(seed, f):
        """Compute one seed, write the EoS to this rank's file, return only the info."""
        entry, info = generate_one_eos(eos_object, seed, layer_to_update)
        if entry is not None:
            f.write(json.dumps(entry) + "\n")
            f.flush()
        info["rank"] = rank
        return info

    if comm is not None:
        comm.Barrier() 
    #comm.Barrier()                       # start timing when every rank has finished importing

    # ---------- workers ----------
    if rank > 0:
        with open(part_file(rank), "w") as f:
            comm.send(None, dest=0)
            while (seed := comm.recv(source=0)) is not None:
                comm.send(run_seed(seed, f), dest=0)
        comm.gather(prepare_part(part_file(rank)), root=0)     # parallel merge step
        os.remove(part_file(rank))
        return

    # ---------- rank 0 ----------
    infos, n_ok, next_seed, t0 = [], 0, 0, time.perf_counter()

    def want_more():
        return n_ok < n_target and (nmax_iteration is None or next_seed < nmax_iteration)

    def record(info):
        nonlocal n_ok
        infos.append(info)
        if info["ok"]:
            n_ok += 1
            if n_ok % 1000 == 0:
                print(f"{n_ok}/{n_target} EoSs done", flush=True)
        else:
            print(f"seed {info['seed']} failed: {info['error']}", flush=True)

    if size == 1:                                              # serial run
        with open(part_file(0), "w") as f:
            while want_more():
                record(run_seed(next_seed, f))
                next_seed += 1
    else:
        status, active = MPI.Status(), n_workers
        while active:
            info = comm.recv(source=MPI.ANY_SOURCE, status=status)
            if info is not None:
                record(info)
            if want_more():
                comm.send(next_seed, dest=status.Get_source())
                next_seed += 1
            else:
                comm.send(None, dest=status.Get_source())
                active -= 1

    wall = time.perf_counter() - t0                            # sampling is finished
    t_merge = time.perf_counter()
    if size == 1:
        results = [prepare_part(part_file(0))]
    else:
        results = comm.gather(None, root=0)                    # waits for all workers
    save(prefix, eos_object, results, sorted(infos, key=lambda i: i["seed"]),
         wall, t_merge, size)
    if size == 1:
        for r in results:
            try:
                os.remove(r["fragment"])
            except FileNotFoundError:
                pass
        
        #os.remove(part_file(0))





