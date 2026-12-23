"""
MIT bag model with O(alpha_s) corrections (Farhi & Jaffe 1984), T = 0,
beta-equilibrated and locally charge-neutral u,d,s,e,mu matter.

Units: masses, mu, Lambda, B^{1/4} in MeV; densities in fm^-3;
pressure and energy density in MeV/fm^3.
"""
import numpy as np
from scipy.optimize import brentq
import nucleardatapy as nuda
HBARC = nuda.cst.hbc # MeV fm


class setupMITB:
    """
    Parameters (keywords)
    ---------------------
    m_ud       : common u,d mass, or give m_u and m_d separately
    m_s        : strange quark mass
    a4         : 1 - 2 alpha_s / pi
    Lambda_QCD : renormalization scale in Eq. for potential  of Farhi, E., & Jaffe, R. L. 1984, PhRvD, 30, 2379,
    B14        : B^{1/4} in MeV   (or B : bag constant in MeV/fm^3)
    antimuons  : allow mu+ when mu_mu < -m_mu (default False);
                 positrons are always kept
    nb         : optional array of baryon densities (fm^-3)
    """

    def __init__(self, **parameters):
        p = dict(m_ud=5.0, m_s=100.0, a4=0.7, Lambda_QCD=300.0,
                 B14=145.0, antimuons=False, den_array=np.linspace(nuda.cst.nsat, 3., 281))
        unknown = set(parameters) - set(p) - {"m_u", "m_d", "B"}
        if unknown:
            raise TypeError(f"Unknown parameter(s): {sorted(unknown)}")
        if "B" in parameters and "B14" in parameters:
            raise ValueError("Give either B or B14, not both")
        p.update(parameters)

        self.m_u = float(p.get("m_u", p["m_ud"]))
        self.m_d = float(p.get("m_d", p["m_ud"]))
        self.m_s = float(p["m_s"])
        self.m_e , self.m_muon  = nuda.cst.mec2, nuda.cst.mmuc2
        
        self.antimuons = bool(p["antimuons"])
        self.a4 = float(p["a4"])
        self.alpha_s = 0.5 * np.pi * (1.0 - self.a4)
        self.Lambda_QCD = float(p["Lambda_QCD"])
        den_max=p.get("den_max")
        self.den_max=20. * nuda.cst.nsat if den_max is None else den_max
        self.den_array = np.linspace(nuda.cst.nsat,self.den_max,250) if p.get("den_array") is None else  np.asarray(p["den_array"],dtype=float)
        #print(self.den_array,HBARC,self.m_e , self.m_muon)
        
        if "B" in p:
            self.B = float(p["B"])                    # MeV/fm^3
        else:
            self.B = float(p["B14"])**4 / HBARC**3    # MeV/fm^3
        self.B14 = (self.B * HBARC**3)**0.25

        self._solve_eos(np.atleast_1d(self.den_array))
        
    # ------------------------------------------------------------------
    # single species; returns (Omega [MeV^4], n [MeV^3])
    # ------------------------------------------------------------------
    def _quark(self, mu, m):
        if mu <= m:
            return 0.0, 0.0
        al = self.alpha_s
        if m == 0.0:
            return (-self.a4 * mu**4 / (4 * np.pi**2),
                    self.a4 * mu**3 / np.pi**2)

        k = np.sqrt((mu - m) * (mu + m))
        L = np.log((mu + k) / m)
        lm = np.log(mu / m)
        lL = np.log(self.Lambda_QCD / mu)
        X = mu * k - m**2 * L

        omega_free = -(mu * k * (mu**2 - 2.5 * m**2)
                       + 1.5 * m**4 * L) / (4 * np.pi**2)
        omega_int = al / (2 * np.pi**3) * (
            3 * X**2 - 2 * k**4 - 3 * m**4 * lm**2 + 6 * lL * m**2 * X)
        omega = omega_free + omega_int

        # n = -dOmega/dmu (analytic)
        n = k**3 / np.pi**2 - al / (2 * np.pi**3) * (
            12 * X * k - 8 * mu * k**2 - 6 * m**4 * lm / mu
            - 6 * m**2 * X / mu + 12 * m**2 * k * lL)

        # Near threshold the O(alpha_s) term gives Omega > 0 (negative
        # partial pressure). The flavour is then left unpopulated.
        if omega >= 0.0:
            return 0.0, 0.0
        return omega, n

    @staticmethod
    def _lepton(mu, m):
        """Free Fermi gas, g = 2. Negative mu means antiparticles."""
        a = abs(mu)
        if a <= m:
            return 0.0, 0.0
        k = np.sqrt((a - m) * (a + m))
        L = np.log((a + k) / m)
        omega = -(a * k * (a**2 - 2.5 * m**2)
                  + 1.5 * m**4 * L) / (12 * np.pi**2)
        return omega, np.sign(mu) * k**3 / (3 * np.pi**2)

    def _muons(self, mu):
        if mu < 0 and not self.antimuons:
            return 0.0, 0.0
        return self._lepton(mu, self.m_muon)

    # ------------------------------------------------------------------
    # beta equilibrium: mu_d = mu_s = mu_u + mu_e,  mu_mu = mu_e
    # ------------------------------------------------------------------
    def _state(self, mu_d):
        om_d, n_d = self._quark(mu_d, self.m_d)
        om_s, n_s = self._quark(mu_d, self.m_s)

        def charge(mu_e):
            n_u = self._quark(mu_d - mu_e, self.m_u)[1]
            n_e = self._lepton(mu_e, self.m_e)[1]
            n_mu = self._muons(mu_e)[1]
            return (2 * n_u - n_d - n_s) / 3.0 - n_e - n_mu

        mu_e = brentq(charge, -mu_d, mu_d, xtol=1e-12)
        mu_u = mu_d - mu_e
        om_u, n_u = self._quark(mu_u, self.m_u)
        om_e, n_e = self._lepton(mu_e, self.m_e)
        om_mu, n_mu = self._muons(mu_e)

        omega = (om_u + om_d + om_s + om_e + om_mu) / HBARC**3 + self.B
        n_u, n_d, n_s, n_e, n_mu = (x / HBARC**3
                                    for x in (n_u, n_d, n_s, n_e, n_mu))
        eps = (omega + mu_u * n_u + mu_d * (n_d + n_s)
               + mu_e * (n_e + n_mu))
        den_baryon = (n_u + n_d + n_s) / 3.0
        inv = 1.0 / den_baryon if den_baryon > 0 else 0.0
        #print(den_baryon)
        charge_sol= (2 * n_u - n_d - n_s) / 3.0 - n_e - n_mu
        return dict(pre=-omega, eps=eps, den=den_baryon,
                    x_u=n_u*inv, 
                    x_d=n_d*inv, 
                    x_s=n_s*inv, 
                    x_e=n_e*inv,
                    x_muon=n_mu*inv,
                    Q_tot= charge_sol,
                    mu_u=mu_u, mu_d=mu_d, mu_s=mu_d,
                    mu_e=mu_e, mu_mu=mu_e, mu_B=mu_u + 2 * mu_d)

    def _solve_eos(self, nb):
        rows = []
        for target in nb:
            f = lambda mu: self._state(mu)["den"] - target
            lo, hi = max(self.m_d, 1.0) + 1e-6, 1000.0
            while f(hi) < 0:
                hi *= 1.5
            state = self._state(brentq(f, lo, hi, xtol=1e-11))
            # skip densities inside the jump at the s-quark onset
            if abs(state["den"] - target) < 1e-6:
                rows.append(state)
        if not rows:
            raise RuntimeError("No solution for the requested densities")
        for key in rows[0]:
            setattr(self, key, np.array([r[key] for r in rows]))
        self.baryon_density = self.den
        
    def get_eos(self):
        """Return the physical positive-pressure EoS, or None if invalid."""
        if any(not hasattr(self, key) or getattr(self, key) is None
               for key in ("den", "pre", "eps")):
            return None

        if not (len(self.den) == len(self.pre) == len(self.eps)):
            return None

        mask = np.isfinite(self.den) & np.isfinite(self.pre) & np.isfinite(self.eps)
        mask &= (self.pre > 0) & (self.den > 0)

        if not np.any(mask):
            return None

        for key, value in vars(self).copy().items():
            if isinstance(value, np.ndarray) and value.ndim > 0 and len(value) == len(mask):
                setattr(self, key, value[mask])

        return self

"""
if __name__ == "__main__":
    eos = MITB(m_ud=5.0, m_s=100.0, a4=0.7, Lambda_QCD=300.0, B14=100.0)
    print(" nb[fm^-3]     P[MeV/fm^3]   eps[MeV/fm^3]")
    for i in range(0, len(eos.den), 40):
        print(f"{eos.den[i]:8.3f} {eos.pre[i]:14.3f} {eos.eps[i]:14.3f} {eos.Q_tot[i]:.3e}")
"""
