"""Physical constants used throughout the plugin (SI units)."""

#: Speed of light in vacuum (m/s).
C_LIGHT = 299_792_458.0

#: Mean Earth radius used by the specification (m).
R_EARTH = 6_371_000.0

#: Standard-atmosphere effective Earth radius factor for radio waves.
K_STANDARD = 4.0 / 3.0

#: ISA sea-level air density (kg/m^3).
RHO_0 = 1.225

#: Knife-edge diffraction loss at grazing incidence (nu = 0), in dB.
#: 20*log10(2) = 6.0206 dB - the loss at the geometric shadow boundary.
GRAZING_LOSS_DB = 6.020599913279624

#: Lower validity bound of the ITU-R P.526 J(nu) approximation.
NU_ITU_MIN = -0.78
