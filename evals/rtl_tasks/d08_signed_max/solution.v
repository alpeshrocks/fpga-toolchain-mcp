module signed_max (
    input  wire signed [7:0] a,
    input  wire signed [7:0] b,
    output wire signed [7:0] max
);
    assign max = (a > b) ? a : b;
endmodule
