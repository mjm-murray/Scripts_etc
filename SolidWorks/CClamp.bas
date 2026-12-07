'==============================================================================
' 3D-printable C-clamp with a 25 mm screw  (SolidWorks VBA macro)
' Builds TWO parts (left open, unsaved):
'   1) Clamp frame with a modelled internal thread in the upper arm
'   2) Matching screw (threaded shaft + round head)
' Print the frame flat (Z up) so the layers lie in the plane of the "C".
' All dimensions in mm; the API itself works in metres (see MM).
'
' Install: SolidWorks > Tools > Macro > New..., then in the VBA editor
'          File > Import File... > this .bas, delete the empty module, press F5.
' NOTE: written without access to SolidWorks - if a sweep/cut call errors,
'       record the same feature manually and compare the argument lists.
'==============================================================================
Option Explicit

Dim swApp As SldWorks.SldWorks

Const MM As Double = 0.001

' ---- Thread ----------------------------------------------------------------
Const SCREW_D As Double = 25        ' nominal screw diameter
Const PITCH As Double = 4           ' coarse pitch prints much better than fine
Const CLR As Double = 0.4           ' radial clearance each side (FDM)
Const THREAD_H As Double = 2.6      ' thread depth (~0.65 * pitch)
Const TAN30 As Double = 0.57735     ' 60 deg V thread flank
Const TIP_HALF As Double = 0.2      ' half width of flat at groove root

' ---- Frame -----------------------------------------------------------------
Const SPINE As Double = 40          ' backbone width
Const ARM As Double = 40            ' arm thickness (= thread length)
Const GAP As Double = 50            ' clamping capacity (jaw opening)
Const REACH As Double = 100         ' overall X length of arms
Const FRAME_T As Double = 45        ' frame thickness (Z), must exceed thread dia + walls
Const AXIS_X As Double = 70         ' screw axis position along the arm

' ---- Screw -----------------------------------------------------------------
Const SHAFT_L As Double = 80
Const HEAD_D As Double = 45
Const HEAD_T As Double = 12

' If the hole/thread is cut the wrong way (nothing appears in the upper arm)
' flip this.
Const CUT_FLIP As Boolean = True

Sub main()
    Set swApp = Application.SldWorks
    BuildFrame
    BuildScrew
End Sub

'------------------------------------------------------------------------------
Private Function NewPart() As SldWorks.ModelDoc2
    Dim tpl As String
    tpl = swApp.GetUserPreferenceStringValue(swUserPreferenceStringValue_e.swDefaultTemplatePart)
    If tpl = "" Then
        MsgBox "No default part template set (Tools > Options > Default Templates)."
        End
    End If
    Set NewPart = swApp.NewDocument(tpl, 0, 0, 0)
End Function

' Closed polygon from a flat array x1,y1,x2,y2,... in mm, on the active sketch
Private Sub Poly(part As SldWorks.ModelDoc2, pts As Variant)
    Dim n As Long, i As Long, j As Long
    n = (UBound(pts) + 1) / 2
    For i = 0 To n - 1
        j = (i + 1) Mod n
        part.SketchManager.CreateLine pts(2 * i) * MM, pts(2 * i + 1) * MM, 0, _
                                      pts(2 * j) * MM, pts(2 * j + 1) * MM, 0
    Next i
End Sub

Private Sub SelPlane(part As SldWorks.ModelDoc2, nm As String)
    part.ClearSelection2 True
    part.Extension.SelectByID2 nm, "PLANE", 0, 0, 0, False, 0, Nothing, 0
End Sub

' Round sketch on Top plane (XZ), centre (cx, 0) - returns the sketch feature
Private Function TopCircle(part As SldWorks.ModelDoc2, cx As Double, r As Double) As SldWorks.Feature
    SelPlane part, "Top Plane"
    part.SketchManager.InsertSketch True
    part.SketchManager.CreateCircleByRadius cx * MM, 0, 0, r * MM
    part.SketchManager.InsertSketch True
    Set TopCircle = part.FeatureByPositionReverse(0)
End Function

' Helical groove swept along +Y, axis at x=cx, profile drawn on Front plane.
'   rWide  = radius of the wide end of the groove, rNarrow = radius of the narrow end
Private Sub CutThread(part As SldWorks.ModelDoc2, cx As Double, rWide As Double, _
                      rNarrow As Double, height As Double)
    Dim helixSk As SldWorks.Feature, helix As SldWorks.Feature, prof As SldWorks.Feature
    Dim rMid As Double, hw As Double, hn As Double
    rMid = (rWide + rNarrow) / 2
    hn = TIP_HALF
    hw = TIP_HALF + Abs(rWide - rNarrow) * TAN30

    ' helix path: circle on Top plane, start point lands on Front plane at x = cx + rMid
    Set helixSk = TopCircle(part, cx, rMid)
    part.ClearSelection2 True
    helixSk.Select2 False, 0
    ' Reversed, Clockwise (right hand), Tapered, Outward, defined-by (0 = height & pitch),
    ' height, pitch, revolutions, taper angle, start angle
    Set helix = part.FeatureManager.InsertHelix(False, True, False, False, 0, _
                                                height * MM, PITCH * MM, 0, 0, 0)
    If helix Is Nothing Then MsgBox "Helix failed": End

    ' groove profile on Front plane (trapezoid)
    SelPlane part, "Front Plane"
    part.SketchManager.InsertSketch True
    Poly part, Array(cx + rWide, -hw, cx + rWide, hw, cx + rNarrow, hn, cx + rNarrow, -hn)
    part.SketchManager.InsertSketch True
    Set prof = part.FeatureByPositionReverse(0)

    part.ClearSelection2 True
    prof.Select2 False, 1
    helix.Select2 True, 4
    Dim f As SldWorks.Feature
    Set f = part.FeatureManager.InsertCutSwept4(False, True, 0, False, False, 0, 0, _
            False, 0.01, 0.01, 0, 0, True, True, 0, True, False, True, False)
    If f Is Nothing Then MsgBox "Thread sweep-cut failed (profile must touch helix start)."
End Sub

'------------------------------------------------------------------------------
Private Sub BuildFrame()
    Dim part As SldWorks.ModelDoc2
    Set part = NewPart()

    ' C profile on Front plane. Origin = underside of the threaded (upper) arm,
    ' so the screw hole sketch on the Top plane sits exactly on that face.
    SelPlane part, "Front Plane"
    part.SketchManager.InsertSketch True
    Poly part, Array(0, -GAP - ARM, REACH, -GAP - ARM, REACH, -GAP, SPINE, -GAP, _
                     SPINE, 0, REACH, 0, REACH, ARM, 0, ARM)
    part.SketchManager.InsertSketch True

    ' mid-plane extrude (6 = swEndCondMidPlane)
    part.FeatureManager.FeatureExtrusion2 True, False, False, 6, 0, FRAME_T * MM, 0, _
        False, False, False, False, 0, 0, False, False, False, False, True, True, True, 0, 0, False

    ' core hole (thread minor diameter + clearance), through the upper arm only
    Dim rNut As Double, rMinor As Double
    rNut = SCREW_D / 2 + CLR            ' thread major radius in the nut
    rMinor = rNut - THREAD_H
    TopCircle part, AXIS_X, rMinor
    part.FeatureManager.FeatureCut3 True, CUT_FLIP, False, 0, 0, (ARM + 5) * MM, 0, _
        False, False, False, False, 0, 0, False, False, False, False, False, True, True, True, True, False, _
        0, 0, False

    ' internal thread: wide at the bore, narrow at the root
    CutThread part, AXIS_X, rMinor - 0.3, rNut, ARM + 6

    part.ViewZoomtofit2
End Sub

Private Sub BuildScrew()
    Dim part As SldWorks.ModelDoc2
    Set part = NewPart()

    Dim rMaj As Double, rRoot As Double
    rMaj = SCREW_D / 2 - CLR
    rRoot = rMaj - THREAD_H

    ' shaft along +Y
    TopCircle part, 0, rMaj
    part.ClearSelection2 True
    part.FeatureByPositionReverse(0).Select2 False, 0
    part.FeatureManager.FeatureExtrusion2 True, False, False, 0, 0, SHAFT_L * MM, 0, _
        False, False, False, False, 0, 0, False, False, False, False, True, True, True, 0, 0, False

    ' external thread: wide at the outside, narrow at the root
    CutThread part, 0, rMaj + 0.3, rRoot, SHAFT_L + 4

    ' round head on top of the shaft (start offset = shaft length)
    TopCircle part, 0, HEAD_D / 2
    part.ClearSelection2 True
    part.FeatureByPositionReverse(0).Select2 False, 0
    part.FeatureManager.FeatureExtrusion2 True, False, False, 0, 0, HEAD_T * MM, 0, _
        False, False, False, False, 0, 0, False, False, False, False, True, True, True, _
        2, SHAFT_L * MM, False

    part.ViewZoomtofit2
End Sub
