from enum import Enum


class SpectrometerModel(str, Enum):
    multiSkanSkyHigh = "ThermoFischer Multiskan SkyHigh"
    spectroStarNano = "BMG Labtech SPECTROStar Nano"
    tecanSpark = "Tecan Spark"
    tecanSparkControl = "Tecan Spark (SparkControl)"
    tecanMagellan = "Tecan Magellan"
    spectraMax190 = "Molecular Devices SpectraMax 190"
    biotekEpoch2 = "Agilent Biotek Epoch 2"
    multiskanSpectrum1500 = "ThermoFischer Multiskan Spectrum 1500"
