"""SUMO-veinett for Lillestrøm by fra OpenStreetMap.

  python -m micro.build_net

1. Klipper ut området fra OSM-utdraget (BBBike, samme kilde som makromodellen), med
   hele veier som krysser grensen, svingerestriksjoner og noder med lyskryss/vikeplikt.
2. netconvert lager SUMO-nettet: felt, svingefelt, kryss med prioritet, rundkjøringer
   og lyskryss (standard lysprogram, se config/micro.yaml).
Resultat: cache/micro/lillestrom.net.xml
"""
from __future__ import annotations

import logging

import osmium

from data import config
from .common import area, net_dir, params, run, tool

log = logging.getLogger(__name__)


def extract_osm() -> str:
    w, s, e, n = area()
    src = config.cache_dir("osm_raw") / "Oslo.osm.pbf"
    keep = set(params()["netconvert"]["keep_classes"])
    out = net_dir() / "lillestrom.osm"

    inside = set()

    class Nodes(osmium.SimpleHandler):
        def node(self, nd):
            if w <= nd.location.lon <= e and s <= nd.location.lat <= n:
                inside.add(nd.id)

    Nodes().apply_file(str(src))
    ways, need = set(), set()

    class Ways(osmium.SimpleHandler):
        def way(self, wy):
            if wy.tags.get("highway") in keep and any(r.ref in inside for r in wy.nodes):
                ways.add(wy.id)
                need.update(r.ref for r in wy.nodes)

    Ways().apply_file(str(src))
    if out.exists():
        out.unlink()
    wr = osmium.SimpleWriter(str(out))

    class Write(osmium.SimpleHandler):
        def node(self, nd):
            if nd.id in need:
                wr.add_node(nd)

        def way(self, wy):
            if wy.id in ways:
                wr.add_way(wy)

        def relation(self, rl):
            if rl.tags.get("type") == "restriction" and any(m.type == "w" and m.ref in ways for m in rl.members):
                wr.add_relation(rl)

    Write().apply_file(str(src))
    wr.close()
    log.info("OSM-utdrag: %d veier, %d noder -> %s", len(ways), len(need), out.name)
    return out


def build() -> str:
    p = params()["netconvert"]
    osm = extract_osm()
    w, s, e, n = area()
    net = net_dir() / "lillestrom.net.xml"
    run([tool("netconvert"), "--osm-files", osm, "-o", net,
         "--geometry.remove", "--ramps.guess", "--junctions.join", "--roundabouts.guess",
         "--tls.guess-signals", "--tls.join",
         "--tls.default-type", p["tls_default_type"], "--tls.cycle.time", p["tls_cycle_s"],
         "--keep-edges.in-geo-boundary", f"{w},{s},{e},{n}",
         "--remove-edges.isolated", "--keep-edges.components", "1",
         "--osm.turn-lanes", "--osm.lane-access", "false",
         "--edges.join", "--no-turnarounds.except-deadend", "--output.street-names",
         "--output.original-names", "--proj.utm", "--no-warnings", "--verbose", "false"])
    fix_roundabout_exits(net, net)
    log.info("SUMO-nett skrevet: %s", net)
    return net


def fix_roundabout_exits(src, dst) -> int:
    """La indre felt i tofelts rundkjøringer kjøre ut i indre felt på tofelts utkjøringer.

    netconvert lar bare ytre felt kjøre ut (ytre -> begge utfelt). Da må all trafikk som skal ut
    samles i ytre felt rett foran neste innkjøring, og rundkjøringene på hovedveiene
    (Lillestrømbrua, Rv 159, Fetveien, Jernbanegata) får omtrent halv kapasitet. Her: ytre -> ytre,
    indre -> indre, slik de er skiltet og oppmerket.
    """
    import sumolib
    sn = sumolib.net.readNet(str(src))
    lines = []
    for rb in sn.getRoundabouts():
        ring = set(rb.getEdges())
        for e in ring:
            ed = sn.getEdge(e)
            if ed.getLaneNumber() < 2:
                continue
            node = ed.getToNode()
            for o in node.getOutgoing():
                if o.getID() in ring or o.getLaneNumber() < 2:
                    continue
                cons = {(c.getFromLane().getIndex(), c.getToLane().getIndex()) for c in node.getConnections()
                        if c.getFrom().getID() == e and c.getTo().getID() == o.getID()}
                if any(a >= 1 for a, _ in cons):
                    continue
                if (0, 1) in cons:
                    lines.append(f'  <delete from="{e}" to="{o.getID()}" fromLane="0" toLane="1"/>')
                lines.append(f'  <connection from="{e}" to="{o.getID()}" fromLane="1" toLane="1"/>')
    if not lines:
        return 0
    con = net_dir() / "rundkjoring_ut.con.xml"
    con.write_text("<connections>\n" + "\n".join(lines) + "\n</connections>\n")
    run([tool("netconvert"), "-s", src, "--connection-files", con, "-o", dst, "--no-warnings", "--verbose", "false"])
    n = sum("<connection" in ln for ln in lines)
    log.info("Rundkjøringer: indre felt får kjøre ut på %d tofelts utkjøringer", n)
    return n


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    net = build()
    import sumolib
    nt = sumolib.net.readNet(str(net))
    tls = nt.getTrafficLights()
    print(f"{len(nt.getEdges())} lenker, {len(nt.getNodes())} kryss, {len(tls)} lyskryss")


if __name__ == "__main__":
    main()
